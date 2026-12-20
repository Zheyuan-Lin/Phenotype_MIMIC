"""E01 数据集:摄入 MIMIC-IV 正文 → 清理 → 查重 → 划分 → 校验 → 发布。

    python3 scripts/e01_dataset.py build  <discharge.csv> <MIPA-datacard 目录>
    python3 scripts/e01_dataset.py verify

规则见 docs/E01_SPLIT_RULES.md。失败一律抛 DataError 并中止 —— 不用 assert,
因为 python -O 会把 assert 全部去掉,那样"检查没跑"会伪装成"检查通过"。

三条贯穿全文件的设计:

**分区是 (患者标识, 官方分区) 的纯函数。** assign() 不读任何映射表,所以同一患者
永远落在同一分区,与名单顺序、长度、机器无关;增删患者不移动其他任何人。
split.csv 是它的**产出**供重放审计,不是它的输入。

**两套键空间。** note_id 的形态是 <subject_id>-DS-<n>(已核实 1,388/1,388),
它等于患者标识。文件名、请求号、缓存键、日志一律用 doc_key,受控键只留在
controlled/key_map.csv(400)。

**先暂存后发布。** 全部校验在 .staging/ 内完成,通过才整体换入。校验失败时
正式产物保持上一版,不会留下一棵写了一半、看起来却很正常的数据树。
"""

import collections, csv, hashlib, itertools, os, pathlib, re, shutil, sys
from datetime import datetime, timezone

csv.field_size_limit(sys.maxsize)   # 临床正文远超 csv 默认的 131,072 字段上限

SEED = "E01-20261217"        # 换 SEED = 重新划分 = 作废此前所有结果
BUILD_SHARE = 0.70           # 开发池内 build 的哈希阈值(不是定额排序)
TEXT_COLUMNS = ("text", "note_text", "TEXT")
OFFICIAL_SETS = frozenset({"test", "validation"})   # 官方文件只允许这两个值
LABEL_VALUES = frozenset({"0", "1", ""})            # 参考标签只允许这三种

#: 全部 16 个临床表型 —— 本轮在**所有**表型上评估,没有白名单。
#: `none` 不在其中:它是"以上均无"的派生标志,不是一个表型。
PHENOTYPES = (
    "alcohol_abuse", "c_diff_complication", "c_diff_past", "dementia",
    "depression", "diabetes_type_1", "diabetes_type_2", "hfpef", "hfref",
    "hypertension", "metastatic_cancer", "obesity", "rheumatoid_arthritis",
    "sle", "vte_complication", "vte_past",
)

SHINGLE, JACCARD = 5, 0.90   # 近重复阈值 —— 仅用于筛查,由人复核裁定
SUBTREES = ("raw", "controlled", "derived", "sealed")

#: 旧产物路径特征(规则 D)。本轮每一个数都必须可追溯到本轮请求。
LEGACY_PATTERNS = ("mipa-workspace", "legacy-copy", "/MIPA/", "_archive",
                   "wave1", "wave2", "pre_resplit", "gpt4o_predictions",
                   "train/indexes")


class DataError(RuntimeError):
    """数据不满足协议要求。一律中止,不降级为警告。"""


def fail(msg):
    raise DataError(msg)


# ------------------------------------------------------------------- 权限

#: 角色 × 分区 -> gold 可见粒度。"sealed" 由 access() 按封存状态解析。
ACCESS = {
    "predictor":   {"build": "none",        "val": "none",        "test": "none"},
    "tool":        {"build": "none",        "val": "none",        "test": "none"},
    "subagent":    {"build": "none",        "val": "none",        "test": "none"},
    "optimizer_a": {"build": "per_example", "val": "aggregate",   "test": "none"},
    "optimizer_b": {"build": "per_example", "val": "none",        "test": "none"},
    "optimizer_c": {"build": "per_example", "val": "aggregate",   "test": "none"},
    "scorer":      {"build": "per_example", "val": "per_example", "test": "sealed"},
}

#: A 与 C 的差别不在粒度而在**节奏** —— 什么时候放汇总分。
VAL_CADENCE = {"optimizer_a": "per_edit", "optimizer_c": "per_batch"}


def access(role, split, sealed=True):
    """角色此刻能以什么粒度读 gold:"none" / "aggregate" / "per_example"。

    全部表型同等对待(本轮无白名单),所以不按表型门控。

    **这是一个声明,不是强制。** 它返回一个字符串,本文件没有任何地方用它拦截
    读取 —— 真正的隔离必须由运行环境提供(独立进程、独立凭据、Controller 不可
    被 Evolution Engine 修改)。在那之前,这张表只是"应该是什么样"的单一事实源。
    """
    if role not in ACCESS:
        fail(f"未知角色 {role!r},可选 {sorted(ACCESS)}")
    if split not in ("build", "val", "test"):
        fail(f"未知分区 {split!r}")
    grain = ACCESS[role][split]
    if grain == "sealed":
        return "none" if sealed else "per_example"
    return grain


# -------------------------------------------------------------- 受控区与键

def root():
    raw = os.environ.get("E01_DATA_ROOT")
    if not raw:
        fail("E01_DATA_ROOT 未设置。正文不在仓库内,必须显式指向受控区,"
             "例如 export E01_DATA_ROOT=~/mimic-controlled/e01")
    path = pathlib.Path(raw).expanduser()
    if not path.is_absolute():
        fail(f"E01_DATA_ROOT 必须是绝对路径,收到 {raw!r}")
    return path


def salt():
    """受控区的盐,存在树外($ROOT/SALT)所以不随发布被换掉。

    **一经生成不得更换** —— 换盐等于把全部产物重新编号。已有产物时拒绝重新生成:
    自动再生一把新盐会悄悄把同一批患者映射成另一组键。
    """
    f = root() / "SALT"
    if not f.exists():
        existing = [root() / s for s in SUBTREES]
        if any(p.exists() for p in existing):
            fail(f"{f} 不存在,但受控区已有产物。盐丢失无法重建既有键 —— "
                 "先找回原盐,不要让它自动再生。")
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_bytes(os.urandom(32).hex().encode())
        f.chmod(0o400)
    return f.read_bytes().strip()


def key(value, purpose):
    """受控键 -> 不透明键。doc 与 pat 两个用途分开,互不相关。"""
    return hashlib.sha256(b"\x1f".join(
        (salt(), purpose.encode(), str(value).encode()))).hexdigest()[:16]


def note_path(doc_key, base=None):
    return (base or root()) / "raw" / "notes" / f"{doc_key}.txt"


def text(doc_key):
    """只读原文,**单篇**读取 —— 不提供列目录,目录列表本身就是样本清单。"""
    return note_path(doc_key).read_text(encoding="utf-8")


def put(path, blob, mode=0o444):
    path.unlink(missing_ok=True)       # 已有的是 444,直接写会 PermissionError
    path.write_bytes(blob if isinstance(blob, bytes) else blob.encode("utf-8"))
    path.chmod(mode)


def put_csv(path, rows, fields, mode=0o444):
    path.unlink(missing_ok=True)
    with open(path, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        w.writerows(rows)
    path.chmod(mode)


def read_csv(path):
    with open(path, newline="") as f:
        return list(csv.DictReader(f))


# --------------------------------------------------------------- 分区与查重

def position(patient_id):
    """患者标识 -> [0, 1) 上的确定性位置。"""
    return int(hashlib.sha256(f"{SEED}:{patient_id}".encode())
               .hexdigest()[:16], 16) / 2**64


def assign(patient_id, official_set):
    """(患者标识, 官方分区) -> "build" | "val" | "test"。

    官方分区必须恰好是 "test" 或 "validation"。拼写错误、空值、None 一律报错 ——
    此前写成 `if official_set == "test"` 加 else 兜底,`"TEST"` 会静默落进 build。

    Test 继承官方 patient_grouped_split.csv 的 test 半(已核实 1,011 患者 0 人
    跨区)。官方另一半名为 "validation",但它是我们的**整个开发池**,再按患者
    哈希切成 build/val —— 不要把它当成我们的 val。
    """
    if official_set not in OFFICIAL_SETS:
        fail(f"官方分区值非法:{official_set!r},只允许 {sorted(OFFICIAL_SETS)}")
    if official_set == "test":
        return "test"
    return "build" if position(patient_id) < BUILD_SHARE else "val"


def normalise(body):
    """查重专用标准化。**绝不作模型输入。**"""
    body = re.sub(r"\[\*\*[^]]*\*\*\]", " ", body.lower())   # 去脱敏占位符
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9 ]+", " ", body)).strip()


def shingles(clean):
    """连续 5 词片段的确定性哈希集合。

    **不用内置 hash()** —— 它对 str 做进程级随机化(PYTHONHASHSEED),同一份文本
    在两次运行里会得到不同的片段哈希,候选集合因此随运行变化。blake2b 是确定的。
    """
    words = clean.split()
    return {hashlib.blake2b(" ".join(words[i:i + SHINGLE]).encode(),
                            digest_size=8).digest()
            for i in range(max(len(words) - SHINGLE + 1, 1))}


def near_duplicates(sets):
    """全量两两精确 Jaccard,按集合大小预筛。

    1,388 份只有 C(1388,2) = 962,578 对,完全比得起 —— 不必用 LSH,也就没有
    LSH 的漏检。预筛是无损的:Jaccard ≥ t 蕴含 min/max 规模比 ≥ t。
    """
    order = sorted(sets, key=lambda k: (len(sets[k]), k))
    out = []
    for i, a in enumerate(order):
        na = len(sets[a])
        for b in order[i + 1:]:
            if na < JACCARD * len(sets[b]):      # 规模比已不可能达标,后面更不可能
                break
            inter = len(sets[a] & sets[b])
            j = inter / (na + len(sets[b]) - inter or 1)
            if j >= JACCARD:
                out.append((a, b, round(j, 4)))
    return sorted(out)


def components(pairs, keys):
    """把重复关系连成完整重复簇(connected components)。

    两两列对不够:A~B 与 B~C 必须和 A 落在同一簇,否则"整簇隔离"无从谈起。
    """
    parent = {k: k for k in keys}

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    for a, b, *_ in pairs:
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[ra] = rb
    groups = collections.defaultdict(list)
    for k in keys:
        groups[find(k)].append(k)
    return {r: sorted(ks) for r, ks in groups.items() if len(ks) > 1}


# ------------------------------------------------------------------- 输入

def load_inputs(discharge, datacard):
    """读标签与官方分区,并做全部唯一性与一致性检查。

    dict 推导会**静默覆盖**重复键,所以唯一性必须在建 dict 之前查。
    """
    for p in (discharge, datacard):
        hit = [s for s in LEGACY_PATTERNS if s in str(p)]
        if hit:
            fail(f"输入路径含旧产物特征 {hit}:{p}。本轮结果必须全部可追溯到本轮请求。")

    label_rows = read_csv(f"{datacard}/data/annotations/labels.csv")
    dup = [k for k, n in collections.Counter(
        r["note_id"] for r in label_rows).items() if n > 1]
    if dup:
        fail(f"labels.csv 有 {len(dup)} 个重复 note_id:{dup[:5]}")

    split_rows = read_csv(
        f"{datacard}/data/cohort/test_val/patient_grouped_split.csv")
    dup = [k for k, n in collections.Counter(
        r["hadm_id"] for r in split_rows).items() if n > 1]
    if dup:
        fail(f"官方分区文件有 {len(dup)} 个重复 hadm_id:{dup[:5]}")

    bad = sorted({r["set"] for r in split_rows} - OFFICIAL_SETS)
    if bad:
        fail(f"官方分区文件含非法 set 值:{bad}")

    labels = {r["note_id"]: r for r in label_rows}
    official = {r["hadm_id"]: r for r in split_rows}
    if set(official) != {r["hadm_id"] for r in labels.values()}:
        fail("官方分区文件与标签文件的 hadm 集合不一致")

    # 官方文件自身的患者分区一致性:同一 subject_id 不得跨两个官方分区
    per_patient = collections.defaultdict(set)
    for r in split_rows:
        per_patient[r["subject_id"]].add(r["set"])
    crossing = [s for s, v in per_patient.items() if len(v) > 1]
    if crossing:
        fail(f"官方分区文件中 {len(crossing)} 位患者跨分区:{crossing[:5]}")

    # 官方文件的 subject_id 必须与标签文件一致(此前只按 hadm_id 取 set,不核患者)
    by_hadm = {r["hadm_id"]: r["subject_id"] for r in labels.values()}
    mismatch = [h for h, r in official.items() if r["subject_id"] != by_hadm[h]]
    if mismatch:
        fail(f"官方分区文件与标签文件的 subject_id 在 {len(mismatch)} 处不一致")

    # 标签取值白名单:此前 `valid = int(v != "")` 会把 "2" 当成有效标签
    for nid, r in labels.items():
        bad = {ph: r[ph] for ph in PHENOTYPES if r[ph] not in LABEL_VALUES}
        if bad:
            fail(f"note {key(nid, 'doc')} 的标签取值非法:{bad},"
                 f"只允许 {sorted(LABEL_VALUES)}")
    return labels, {h: r["set"] for h, r in official.items()}


def select(export_csv, wanted):
    """流式扫过导出文件,只产出 note_id 在 wanted 里的行。

    正文内嵌换行,必须用 csv 解析器 —— grep/awk 会在换行处把一条记录切成两条。
    扫完若有缺失或重复即硬失败:**不得从成功响应倒推研究样本。**
    """
    with open(export_csv, newline="", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        col = next((c for c in TEXT_COLUMNS if c in (reader.fieldnames or [])), None)
        if col is None:
            fail(f"没有正文列,找过 {TEXT_COLUMNS},实有 {reader.fieldnames}")
        seen = set()
        for row in reader:
            nid = row["note_id"]
            if nid in wanted:
                if nid in seen:
                    fail(f"导出文件中 note_id 重复(doc_key={key(nid, 'doc')})")
                seen.add(nid)
                row["__text__"] = row[col]
                yield row
    if wanted - seen:
        fail(f"键集不符:标注有 {len(wanted)} 份,导出中只找到 {len(seen)} 份,"
             f"缺 {len(wanted - seen)} 份。先查提取条件,不要继续。")


# ------------------------------------------------------------------- 构建

def build(discharge, datacard):
    labels, official = load_inputs(discharge, datacard)
    stage = root() / ".staging"
    shutil.rmtree(stage, ignore_errors=True)
    for sub in ("raw/notes", "derived/dedup", "controlled", "sealed"):
        (stage / sub).mkdir(parents=True, exist_ok=True)

    manifest, keymap, index, sets = [], [], {}, {}
    salt_hash = hashlib.sha256(salt()).hexdigest()
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    for row in select(discharge, set(labels)):
        nid = row["note_id"]
        lab = labels[nid]
        if (row["subject_id"], row["hadm_id"]) != (lab["subject_id"], lab["hadm_id"]):
            fail(f"患者/住院键与标注不一致 doc_key={key(nid, 'doc')}")

        source = row["__text__"]
        body = source.replace("\r\n", "\n").replace("\r", "\n")   # 换行标准化
        if not body.strip():
            fail(f"正文为空 doc_key={key(nid, 'doc')}")
        blob = body.encode("utf-8")
        dk, pk = key(nid, "doc"), key(lab["subject_id"], "pat")
        put(note_path(dk, stage), blob)

        clean = normalise(body)
        put(stage / "derived" / "dedup" / f"{dk}.txt", clean)
        sets[dk] = shingles(clean)

        manifest.append({
            "doc_key": dk, "sha256": hashlib.sha256(blob).hexdigest(),
            # 源哈希与提取后哈希分开记:换行标准化改变了字节,两者本就不同
            "source_sha256": hashlib.sha256(source.encode("utf-8")).hexdigest(),
            "bytes": len(blob), "acquired": now,
            "source": "MIMIC-IV-Note v2.2 discharge.csv", "salt_sha256": salt_hash})
        keymap.append({"doc_key": dk, "patient_key": pk, "note_id": nid,
                       "subject_id": lab["subject_id"], "hadm_id": lab["hadm_id"]})
        index[dk] = {"doc_key": dk, "patient_key": pk,
                     "raw_sha256": hashlib.sha256(blob).hexdigest(),
                     "clean_sha256": hashlib.sha256(clean.encode()).hexdigest(),
                     "split": assign(lab["subject_id"], official[lab["hadm_id"]]),
                     "dup_group": "", "status": "included"}

    blocked = deduplicate(index, sets)
    write_products(stage, labels, manifest, keymap, index)
    report(index, manifest)
    integrity(stage, labels)
    if blocked:
        fail(f"{blocked} —— 产物留在 {stage},未发布。"
             "人工复核后才能生成正式可用的数据集;复核人不看标签与预测。")
    promote(stage)
    (root() / "sealed").chmod(0o000)      # 封存:预测侧开跑前会核对它读不到
    print(f"\n已发布到 {root()}(sealed/ 已封存为 000)")


def deduplicate(index, sets):
    """标重复簇。跨分区重复**阻止发布** —— 患者隔离通过不代表文本隔离通过。"""
    exact = collections.defaultdict(list)
    for dk, r in index.items():
        exact[r["clean_sha256"]].append(dk)
    exact_pairs = [(a, b, 1.0) for ks in exact.values() if len(ks) > 1
                   for a, b in itertools.combinations(sorted(ks), 2)]
    near_pairs = near_duplicates(sets)

    clusters = components(exact_pairs + near_pairs, list(index))
    for i, (_, members) in enumerate(sorted(clusters.items())):
        kind = "exact" if any(
            index[a]["clean_sha256"] == index[b]["clean_sha256"]
            for a, b in itertools.combinations(members, 2)) else "near"
        for dk in members:
            index[dk]["dup_group"] = f"{kind}-{i:03d}"

    cross_exact = [(a, b) for a, b, _ in exact_pairs
                   if index[a]["split"] != index[b]["split"]]
    cross_near = [(a, b) for a, b, _ in near_pairs
                  if index[a]["split"] != index[b]["split"]]
    for a, b in cross_near:
        for dk in (a, b):
            if index[dk]["status"] == "included":
                index[dk]["status"] = "pending_review"

    print(f"\n重复簇 {len(clusters)} 个;跨分区完全重复 {len(cross_exact)} 对,"
          f"跨分区近重复 {len(cross_near)} 对(Jaccard ≥ {JACCARD})")
    for a, b in (cross_exact + cross_near)[:10]:
        print(f"  {a} ({index[a]['split']}) ~ {b} ({index[b]['split']})")
    if cross_exact:
        return f"存在 {len(cross_exact)} 对跨分区完全重复,文本隔离未通过"
    if cross_near:
        return (f"存在 {len(cross_near)} 对跨分区近重复待复核,"
                f"{sum(r['status'] == 'pending_review' for r in index.values())} "
                "份已标 pending_review")
    return None


def write_products(stage, labels, manifest, keymap, index):
    put_csv(stage / "raw" / "MANIFEST.csv", manifest, list(manifest[0]))
    put_csv(stage / "controlled" / "key_map.csv", keymap, list(keymap[0]), mode=0o400)
    put_csv(stage / "controlled" / "split.csv",
            [{k: r[k] for k in ("patient_key", "doc_key", "split")}
             for r in index.values()], ["patient_key", "doc_key", "split"])
    put_csv(stage / "derived" / "note_index.csv", list(index.values()),
            list(next(iter(index.values()))))
    put_csv(stage / "sealed" / "reference.csv",
            [{"doc_key": key(nid, "doc"), "phenotype": ph, "reference": lab[ph],
              "valid": int(lab[ph] != "")}
             for nid, lab in labels.items() for ph in PHENOTYPES],
            ["doc_key", "phenotype", "reference", "valid"], mode=0o400)


def promote(stage):
    """校验通过后整体换入。先把旧树挪开,再把暂存树改名就位。"""
    trash = root() / f".previous-{datetime.now(timezone.utc):%Y%m%dT%H%M%SZ}"
    for sub in SUBTREES:
        live = root() / sub
        if live.exists():
            trash.mkdir(parents=True, exist_ok=True)
            live.rename(trash / sub)
        (stage / sub).rename(live)
    shutil.rmtree(stage, ignore_errors=True)
    shutil.rmtree(trash, ignore_errors=True)


# ------------------------------------------------------------------- 校验

def report(index, manifest):
    notes = collections.Counter(r["split"] for r in index.values())
    pats, splits_of = collections.defaultdict(set), collections.defaultdict(set)
    for r in index.values():
        pats[r["split"]].add(r["patient_key"])
        splits_of[r["patient_key"]].add(r["split"])

    print(f"\n摄入 {len(manifest)} 份,{sum(m['bytes'] for m in manifest):,} 字节\n")
    print(f"{'分区':8s} {'小结':>6s} {'患者':>6s} {'标签键':>8s}")
    for s in ("build", "val", "test"):
        print(f"{s:8s} {notes[s]:>6d} {len(pats[s]):>6d} {notes[s]*len(PHENOTYPES):>8d}")
    print(f"{'合计':8s} {sum(notes.values()):>6d} {len(splits_of):>6d} "
          f"{sum(notes.values())*len(PHENOTYPES):>8d}")

    if sum(notes.values()) != len(manifest):
        fail("有小结未分区")
    if set(notes) - {"build", "val", "test"}:
        fail(f"分区名异常 {set(notes)}")
    for a, b in itertools.combinations(("build", "val", "test"), 2):
        if pats[a] & pats[b]:
            fail(f"患者在 {a} 与 {b} 重叠 {len(pats[a] & pats[b])} 人")
    crossing = [p for p, s in splits_of.items() if len(s) > 1]
    if crossing:
        fail(f"{len(crossing)} 位患者跨分区")

    print("\n✓ 每份小结恰好一个分区,三区并集 = 全集")
    print("✓ build/val/test 两两患者交集为 0")
    print(f"✓ {len(splits_of)} 位患者各自只有一个分区")


def integrity(base, labels=None):
    """全部资产的交叉完整性。空清单必须报错 —— 只核"清单里列的文件在不在"
    的话,一个只剩表头的清单会显示"全部一致"。"""
    manifest = read_csv(base / "raw" / "MANIFEST.csv")
    index = read_csv(base / "derived" / "note_index.csv")
    split = read_csv(base / "controlled" / "split.csv")
    keymap = read_csv(base / "controlled" / "key_map.csv")
    ref = read_csv(base / "sealed" / "reference.csv")
    files = {p.stem for p in (base / "raw" / "notes").glob("*.txt")}
    dedup = {p.stem for p in (base / "derived" / "dedup").glob("*.txt")}

    if not manifest:
        fail("MANIFEST.csv 为空")
    sets_ = {"manifest": {m["doc_key"] for m in manifest}, "notes": files,
             "index": {r["doc_key"] for r in index}, "dedup": dedup,
             "split": {r["doc_key"] for r in split},
             "key_map": {r["doc_key"] for r in keymap},
             "reference": {r["doc_key"] for r in ref}}
    for name, s in sets_.items():
        if len(s) != len(manifest):
            fail(f"{name} 有 {len(s)} 个 doc_key,清单有 {len(manifest)} 个")
        if s != sets_["manifest"]:
            fail(f"{name} 的 doc_key 集合与清单不一致"
                 f"(差 {len(s ^ sets_['manifest'])} 个)")
    if len(ref) != len(manifest) * len(PHENOTYPES):
        fail(f"参考表 {len(ref)} 行,应为 {len(manifest)} × {len(PHENOTYPES)}")
    bad = {r["reference"] for r in ref} - LABEL_VALUES
    if bad:
        fail(f"参考表含非法取值 {sorted(bad)}")
    for r in ref:
        if r["valid"] != str(int(r["reference"] != "")):
            fail(f"参考表 valid 与 reference 不符:{r['phenotype']}")

    bad = []
    for m in manifest:
        p = note_path(m["doc_key"], base)
        if not p.exists():
            bad.append((m["doc_key"], "文件缺失"))
        elif hashlib.sha256(p.read_bytes()).hexdigest() != m["sha256"]:
            bad.append((m["doc_key"], "哈希不符"))
    if bad:
        fail(f"{len(bad)} 处哈希异常:{bad[:5]}")

    valid = sum(int(r["valid"]) for r in ref)
    pos = sum(r["reference"] == "1" for r in ref)
    print(f"\n预期键 {len(ref):,} | 有效 {valid:,} | 缺参考 {len(ref)-valid} | "
          f"阳性 {pos:,} | 阴性 {valid-pos:,}")
    print(f"✓ {len(manifest)} 份正文哈希一致,七类资产的 doc_key 集合完全一致")
    return True


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    try:
        if cmd == "build":
            build(sys.argv[2], sys.argv[3])
        elif cmd == "verify":
            (root() / "sealed").chmod(0o500)
            try:
                integrity(root())
            finally:
                (root() / "sealed").chmod(0o000)
        else:
            sys.exit(__doc__)
    except DataError as e:
        sys.exit(f"\n✗ {e}")
