"""数据适配 —— 受控名册、原文与参考 → 任务清单(docs 02、05)。

受控区布局沿用 scripts/e01_dataset.py 的产物:

    controlled/split.csv      patient_key, doc_key, split
    derived/note_index.csv    … dup_group, status
    raw/MANIFEST.csv          doc_key, sha256, …
    raw/notes/<doc_key>.txt
    sealed/reference.csv      doc_key, phenotype, reference, valid

预测侧只拿 `tasks()` 与 `read_note()`。`reference()` 与患者映射只给评分器。
`sealed/` 平时是 000:预测侧开跑前 `check_sealed()` 确认读不到,评分器经
`unsealed()` 读完立即封回。
"""

import contextlib
import csv
import hashlib
import os
import pathlib
import sys

from .core import PHENOTYPES, SPLITS, fail

csv.field_size_limit(sys.maxsize)

TASK_FIELDS = ("doc_key", "phenotype", "note_sha256")

#: 仓库根目录。运行产物(含病历原文的 events.jsonl、逐例 feedback)绝不能落在这里:
#: 仓库有公开远端,一次 `git add -A` 就是一次披露。
REPO = pathlib.Path(__file__).resolve().parents[1]


def guard_output(path):
    """产物目录:拒绝仓库内路径,建成仅本人可读写(0700)。"""
    path = pathlib.Path(path).expanduser().resolve()
    if path == REPO or REPO in path.parents:
        fail(f"产物目录 {path} 在仓库内 —— 运行产物含病历原文,只能写到受控区")
    path.mkdir(parents=True, exist_ok=True)
    path.chmod(0o700)
    return path


@contextlib.contextmanager
def private_files():
    """在此期间新建的文件仅本人可读写(umask 077)。"""
    old = os.umask(0o077)
    try:
        yield
    finally:
        os.umask(old)


#: 参考所在的子目录。平时权限为 000;只有评分器在 `unsealed()` 里短暂打开。
SEALED = "sealed"


def check_sealed(base):
    """预测侧开跑前调用:参考目录必须读不到(docs 05「通过不同读取权限落实」)。

    同一账户下这是一道机械闸而不是强隔离 —— 所有者总能改回权限 —— 但它让
    “预测进程在能读到参考的状态下运行”变成一次显式拒绝,而不是靠代码自觉不读。
    """
    sealed = pathlib.Path(base) / SEALED
    if sealed.exists() and os.access(sealed, os.R_OK | os.X_OK):
        fail(f"{sealed} 当前可读 —— 预测侧不能在参考可读时运行。"
             f"先 chmod 000 {sealed}(e01_dataset.py build/verify 结束时会自动封存)")
    return True


def seal(base):
    sealed = pathlib.Path(base) / SEALED
    if sealed.exists():
        sealed.chmod(0o000)


@contextlib.contextmanager
def unsealed(base):
    """评分器专用:短暂打开参考目录,结束后无论成败都封回 000。"""
    sealed = pathlib.Path(base) / SEALED
    sealed.chmod(0o500)
    try:
        yield sealed
    finally:
        sealed.chmod(0o000)


def root():
    raw = os.environ.get("E01_DATA_ROOT")
    if not raw:
        fail("E01_DATA_ROOT 未设置 —— 正文不在仓库内,必须显式指向受控区")
    path = pathlib.Path(raw).expanduser()
    if not path.is_dir():
        fail(f"{path} 不存在")
    return path


def _rows(path):
    with open(path, newline="", encoding="utf-8") as fh:
        return list(csv.DictReader(fh))


def sha256(raw):
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


# ------------------------------------------------------------ 分区核验(D1)

def check_partition(split_rows, index_rows=()):
    """一份小结只属一人、一名患者的全部住院同区、重复簇不跨区。

    返回 doc_key → (patient_key, split)。任一冲突即中止并列出冲突。
    """
    owner, problems = {}, []
    for row in split_rows:
        doc, patient, split = row["doc_key"], row["patient_key"], row["split"]
        if split not in SPLITS:
            problems.append(f"{doc}: 未知分区 {split!r}")
        if doc in owner and owner[doc] != (patient, split):
            problems.append(f"{doc}: 同一小结关联到 {owner[doc]} 与 {(patient, split)}")
        owner[doc] = (patient, split)

    splits_of = {}
    for patient, split in owner.values():
        splits_of.setdefault(patient, set()).add(split)
    problems += [f"患者 {p} 跨区 {sorted(s)}" for p, s in splits_of.items() if len(s) > 1]

    clusters = {}
    for row in index_rows:
        if row.get("dup_group") and row["doc_key"] in owner:
            clusters.setdefault(row["dup_group"], set()).add(owner[row["doc_key"]][1])
        if row.get("status") not in (None, "", "included"):
            problems.append(f"{row['doc_key']}: 状态 {row['status']!r} 未放行")
    problems += [f"重复簇 {g} 跨区 {sorted(s)}" for g, s in clusters.items() if len(s) > 1]

    if problems:
        fail(f"分区核验未通过({len(problems)} 处):" + "; ".join(sorted(problems)[:10]))
    return owner


def roster(base, split, *, patients=None):
    """某分区的 [(doc_key, patient_key)],按患者键排序。

    `patients=N` 取按患者键排序的前 N 位的**全部住院**,名单预先确定,不按难度抽样。
    """
    owner = check_partition(_rows(base / "controlled" / "split.csv"),
                            _rows(base / "derived" / "note_index.csv")
                            if (base / "derived" / "note_index.csv").exists() else ())
    docs = sorted((d, p) for d, (p, s) in owner.items() if s == split)
    if not docs:
        fail(f"分区 {split} 没有任何小结")
    if patients is not None:
        keep = sorted({p for _, p in docs})[:patients]
        docs = [(d, p) for d, p in docs if p in keep]
    return docs


def note_hashes(base, doc_keys):
    wanted = set(doc_keys)
    out = {r["doc_key"]: r["sha256"] for r in _rows(base / "raw" / "MANIFEST.csv")
           if r["doc_key"] in wanted}
    missing = sorted(wanted - set(out))
    if missing:
        fail(f"MANIFEST.csv 缺 {len(missing)} 份小结的哈希,例如 {missing[:3]}")
    return out


def read_note(base, doc_key, expected_sha256):
    raw = (base / "raw" / "notes" / f"{doc_key}.txt").read_text(encoding="utf-8")
    if not raw.strip():
        fail(f"{doc_key} 正文为空")
    if sha256(raw) != expected_sha256:
        fail(f"{doc_key} 的原文哈希与清单不符")
    return raw


# ------------------------------------------------------------ 任务清单

def expand(hashes, scope=PHENOTYPES):
    """名册 × 表型的笛卡尔积 S,按键排序。"""
    return [{"doc_key": d, "phenotype": p, "note_sha256": hashes[d]}
            for d in sorted(hashes) for p in scope]


def write_tasks(path, tasks):
    with open(path, "w", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=TASK_FIELDS)
        writer.writeheader()
        writer.writerows(tasks)


def read_tasks(path):
    rows = _rows(path)
    if not rows or tuple(rows[0]) != TASK_FIELDS:
        fail(f"{path} 的列应为 {TASK_FIELDS}")
    keys = [(r["doc_key"], r["phenotype"]) for r in rows]
    if len(keys) != len(set(keys)):
        fail(f"{path} 含重复任务键")
    bad = sorted({p for _, p in keys} - set(PHENOTYPES))
    if bad:
        fail(f"{path} 含未知表型 {bad}")
    return rows


# ------------------------------------------------------------ 评分器专用

def reference(base, keys):
    """封存参考 → {(doc_key, phenotype): 0 | 1 | None}。

    `valid=0` 是显式缺失,合法;缺行不合法(验收 D3)。
    """
    wanted = set(keys)
    out = {}
    with unsealed(base) as sealed:
        rows = _rows(sealed / "reference.csv")
    for row in rows:
        key = (row["doc_key"], row["phenotype"])
        if key not in wanted:
            continue
        if key in out:
            fail(f"参考表重复 {key}")
        if row["valid"] == "1":
            if row["reference"] not in ("0", "1"):
                fail(f"{key} 的参考值非法:{row['reference']!r}")
            out[key] = int(row["reference"])
        else:
            out[key] = None
    missing = sorted(wanted - set(out))
    if missing:
        fail(f"参考表缺 {len(missing)} 个键,例如 {missing[:3]} —— 缺行阻断,显式缺失才合法")
    return out


def scoring_inputs(base, tasks, split):
    """评分器的公共准备:从受控名册重建清单逐键比对(D2),核分区,取患者映射与参考。

    返回 (keys, reference, patient_of)。
    """
    docs = sorted({t["doc_key"] for t in tasks})
    if expand(note_hashes(base, docs)) != [dict(t) for t in tasks]:
        fail("运行目录里的 tasks.csv 与受控名册重建的清单不一致")
    owner = check_partition(_rows(base / "controlled" / "split.csv"))
    if any(owner[d][1] != split for d in docs):
        fail(f"清单含不属于 {split} 的小结")
    keys = [(t["doc_key"], t["phenotype"]) for t in tasks]
    return keys, reference(base, keys), {d: owner[d][0] for d in docs}
