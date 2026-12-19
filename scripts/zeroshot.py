#!/usr/bin/env python3
"""E01-Z · Zero-shot 采集驱动。

    # T02 实长预检 —— 不需要端点,不发任何请求
    python3 scripts/zeroshot.py --split build --measure

    # 干跑 —— 真实正文走完整条链路,回复由本地桩给出,不出机器
    python3 scripts/zeroshot.py --split build --patients 5 --dry-run

    # 真实采集
    python3 scripts/zeroshot.py --split build --alias oss120

每个任务是**一份小结 × 一个表型**:独立上下文、一次发送、不调工具、不修复
(验收项 Z01)。正文只在受控区内读,只进工作区和发往白名单端点,**不打印、
不写日志、不进摘要** —— 本脚本的全部输出都是聚合数字。

两条臂:

* `--arm Z`(默认)**只要标签**。这是正式基线。
* `--arm D` 另要逐字引文。**辅助对照**,不作基线 —— 它的引文要求会把"抄错一个
  空格"记成一次任务失败,于是 Z 与 A0 的差里会混进格式失败而不只是临床判断
  (实验设计 2026-12-19)。
"""

import argparse
import csv
import hashlib
import json
import os
import pathlib
import statistics
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from evopheno import DataError, Library, Scheduler, build          # noqa: E402
from evopheno.contract import PHENOTYPES, fail                     # noqa: E402
from evopheno.runtime.budget import Budget                         # noqa: E402
from evopheno.runtime.gateway import Endpoint, Gateway, Generation  # noqa: E402
from evopheno.runtime.loop import run_direct, run_zeroshot          # noqa: E402
from evopheno.scoring.manifest import projection                   # noqa: E402
from evopheno.skills import prompts                                # noqa: E402
from evopheno.skills.text import digest                            # noqa: E402

#: 干跑回复的类型。**都不是**模型输出,只用来证明各条分支都走得通。
STUB_KINDS = ("label", "verbatim", "no_mention", "bad_quote", "malformed",
              "chatty")


# ------------------------------------------------------------------ 受控区

def load_root():
    raw = os.environ.get("E01_DATA_ROOT")
    if not raw:
        fail("E01_DATA_ROOT 未设置 —— 正文不在仓库内,按集群条款也不得外带")
    root = pathlib.Path(raw).expanduser()
    if not root.is_dir():
        fail(f"{root} 不存在")
    return root


def roster(root, split, *, patients=None):
    """分区名册 → [(doc_key, patient_key)]。

    `patients` 给了就只取**按患者键排序的前 N 位**的全部住院(验收项 B01:
    名单预先登记,不按阳性、错误或难度抽样)。
    """
    rows = [r for r in csv.DictReader(open(root / "controlled" / "split.csv"))
            if r["split"] == split]
    if not rows:
        fail(f"{split} 分区在 split.csv 里一行都没有")
    if patients is not None:
        keep = sorted({r["patient_key"] for r in rows})[:patients]
        rows = [r for r in rows if r["patient_key"] in keep]
    return sorted((r["doc_key"], r["patient_key"]) for r in rows)


def read_note(root, doc_key, expected):
    """按 doc_key 单篇取原始字节。**哈希不符就停**,不是警告。"""
    path = root / "raw" / "notes" / f"{doc_key}.txt"
    raw = path.read_text(encoding="utf-8")
    if digest(raw) != expected:
        fail(f"{doc_key} 的原文哈希与 MANIFEST 不符 —— 停止该配置")
    return raw


def note_hashes(root, keys):
    wanted = set(keys)
    out = {}
    for row in csv.DictReader(open(root / "raw" / "MANIFEST.csv")):
        if row["doc_key"] in wanted:
            out[row["doc_key"]] = row["sha256"]
    missing = sorted(wanted - set(out))
    if missing:
        fail(f"MANIFEST.csv 缺 {len(missing)} 份正文的哈希,例如 {missing[:3]}")
    return out


def references(root, keys, scope):
    """封存参考。**评分器侧专用** —— 预测端拿不到,所以只在建清单时读。"""
    path = root / "sealed" / "reference.csv"
    want = {(d, p) for d in keys for p in scope}
    out = {}
    for row in csv.DictReader(open(path)):
        key = (row["doc_key"], row["phenotype"])
        if key in want:
            # `valid=0` 是**显式缺失**,与缺行不是一回事:它照常预测、计成本和
            # 完整度,只是不进有效金标分母(验收项 D04)。
            out[key] = None if row["valid"] != "1" else int(row["reference"])
    missing = sorted(want - set(out))
    if missing:
        fail(f"参考表缺 {len(missing)} 个键,例如 {missing[:3]} —— "
             "参考缺行阻断,显式缺失才合法(验收项 D04)")
    return out


def load_cards(path):
    blob = json.loads(pathlib.Path(path).read_text())
    return Library(blob["cards"] if isinstance(blob, dict) else blob)


# ------------------------------------------------------------------ T02 预检

def measure(root, split, library, roster_rows, *, context_tokens):
    """预排每一个最终输入并统计长度。**不发请求,不送外部 tokenizer。**

    走的是 `run_direct` 的**同一条**代码路径:同样的工作区、同样的首屏裁剪、
    同样的载荷渲染。另搭一条"等价"的量法毫无意义 —— 量到的就不是实际要发的
    东西了。

    长度按字符数报,并附一个保守的 4 字符/token 估计。真实 token 数要等 T0 填上
    端点 tokenizer 才算得准,所以这里只够发现数量级问题,**不足以宣称"全部装得下"**
    (验收项 T01:未知时不能宣称全文)。
    """
    from evopheno.runtime.loop import _initial_view
    from evopheno.runtime.workspace import Workspace

    hashes = note_hashes(root, [d for d, _ in roster_rows])
    scope = sorted(library.revisions())
    per_card, overall, short = {p: [] for p in scope}, [], 0
    for doc_key, _ in roster_rows:
        raw = read_note(root, doc_key, hashes[doc_key])
        for phenotype in scope:
            card = library.read(phenotype)
            ws = Workspace(doc_key, raw, card,
                           Budget(model_requests=1, tool_steps=0,
                                  input_tokens=10 ** 9, output_tokens=10 ** 6),
                           note_sha256=hashes[doc_key])
            units = _initial_view(ws, context_tokens=context_tokens)
            size = len(prompts.system_for("direct")) + len(prompts.payload(
                card, units, "FULL" if len(units) == len(ws.catalogue())
                else "PARTIAL", confirmed_coverage="NONE"))
            if len(units) != len(ws.catalogue()):
                short += 1
            ws.close()
            per_card[phenotype].append(size)
            overall.append(size)
    return {"per_card": {p: _stats(v) for p, v in per_card.items()},
            "overall": _stats(overall),
            # 首屏装不下全文的任务数。这正是 T02「无隐式裁切」要盯的数字。
            "truncated_first_view": short,
            "context_tokens": context_tokens}


def _stats(values):
    if not values:
        return None
    ordered = sorted(values)

    def pct(q):
        return ordered[min(len(ordered) - 1, int(q * len(ordered)))]
    return {"n": len(ordered), "p50": statistics.median(ordered),
            "p95": pct(0.95), "p99": pct(0.99), "max": ordered[-1],
            "est_tokens_max": ordered[-1] // 4}


# ------------------------------------------------------------------ 采集

def make_stub(kind):
    """干跑传输。**不出本机**,只用来证明各条分支都走得通。

    `verbatim` 从载荷里取首行原样引回去 —— 这条最严:引文要逐字命中真实正文、
    单元要在视野内、还要由回执确认未截断。走得通才说明链路真的通,
    而不是"反正都 FAIL"。
    """
    def transport(url, payload, timeout):
        body = json.loads(payload["messages"][-1]["content"])
        lines = body.get("lines") or []
        # 第一行**有实际内容**的行。`units()` 把只含空格的行也算证据单元,
        # 而只含空格的引文会被校验器按 SCHEMA 拒掉 —— 那是桩选错了行,不是链路坏。
        first = next((u for u in lines if u.get("text", "").strip()), {})
        if kind == "label":
            reply = json.dumps({"label": "NEG"})
        elif kind == "chatty":
            # Z 不从解释里猜标签(T03):多一个字段就按 SCHEMA 拒。
            reply = json.dumps({"label": "POS", "reason": "mentions it"})
        elif kind == "malformed":
            reply = "not json at all"
        elif kind == "bad_quote":
            reply = json.dumps({"label": "POS", "basis": "SUPPORT", "evidence": [
                {"unit": first.get("unit", "L0001"), "quote": "这句话不在正文里"}]})
        elif kind == "no_mention":
            reply = json.dumps({"label": "NEG", "basis": "NO_MENTION",
                                "evidence": []})
        else:
            reply = json.dumps({"label": "POS", "basis": "SUPPORT", "evidence": [
                {"unit": first["unit"], "quote": first["text"]}]})
        return {"model": os.environ.get("EVO_DRY_MODEL", "dry-run"),
                "choices": [{"message": {"content": reply},
                             "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 0, "completion_tokens": 0}}
    return transport


def make_gateway(args, run_id):
    if args.dry_run:
        endpoint = Endpoint(alias=args.alias, served_model_id="dry-run",
                            base_url="https://localhost/dry", api="chat",
                            adapter_mode="json_action", service_revision="dry",
                            allowed_hosts=("localhost",))
        return Gateway(endpoint, Generation(temperature=0.0,
                                            max_output_tokens=256,
                                            supports=("max_output_tokens",)),
                       run_id=run_id, transport=make_stub(args.stub))
    prefix = f"EVO_{args.alias.upper()}_"
    need = {k: os.environ.get(prefix + k, "").strip()
            for k in ("MODEL", "ROUTE", "REVISION", "TEMPLATE")}
    absent = [prefix + k for k, v in need.items() if not v]
    if absent:
        fail(f"缺环境变量 {absent} —— 端点身份由受控环境注入(§04.1)")
    hosts = tuple(h for h in os.environ.get("EVO_ALLOWED_HOSTS", "").split(",") if h)
    if not hosts:
        fail("EVO_ALLOWED_HOSTS 未设 —— 空白名单等于不设限")
    # 接口种类按别名注入:medgemma-27b **只有 completions**,而 completions 下
    # 两段提示怎么拼本身就是模板,所以它的 TEMPLATE 要单记一版(§04.2)。
    api = os.environ.get(prefix + "API", "chat").strip() or "chat"
    args.endpoint_api = api
    # 注入的模板标识要**记下来**。原先预检查了这个环境变量、网关却只按
    # api+mode 自算一个 template_id,于是受控环境注入的那一版根本没进产物 ——
    # 四个模型的包法不同时就无从追溯(2026-12-19 复查;§04.1)。
    args.injected_template = need["TEMPLATE"]
    endpoint = Endpoint(alias=args.alias, served_model_id=need["MODEL"],
                        base_url=need["ROUTE"], api=api,
                        adapter_mode="json_action",
                        service_revision=need["REVISION"], allowed_hosts=hosts)
    return Gateway(endpoint, Generation(temperature=0.0, max_output_tokens=256,
                                        supports=("temperature",
                                                  "max_output_tokens")),
                   run_id=run_id)


def collect(root, args, library, roster_rows, manifest):
    gateway = make_gateway(args, args.run_id)
    scheduler = Scheduler(projection(manifest), library, args.run_id)
    hashes = manifest["note_sha256"]
    tally = {}
    for doc_key, _ in roster_rows:
        raw = read_note(root, doc_key, hashes[doc_key])
        for phenotype in sorted(library.revisions()):
            key = (doc_key, phenotype)
            lease = scheduler.claim(key)
            scheduler.budget(lease, model_requests=1, tool_steps=0,
                             input_tokens=args.input_tokens,
                             output_tokens=args.output_tokens)
            runner = run_zeroshot if args.arm == "Z" else run_direct
            with scheduler.workspace(lease, raw) as ws:
                state, _ = runner(ws, gateway, scheduler._budget[key],
                                  scheduler, key,
                                  context_tokens=args.context_tokens)
            tally[state] = tally.get(state, 0) + 1
    return scheduler, tally


def seal(scheduler, library, args, target):
    """原子发布封存产物。预测恰好五列,启用哈希时加 note_sha256 一列。"""
    target.mkdir(parents=True, exist_ok=True)
    rows = scheduler.predictions()
    with open(target / "predictions.csv", "w", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    (target / "run_manifest.json").write_text(json.dumps({
        "run_id": args.run_id, "split": args.split, "arm": args.arm,
        "model_alias": args.alias, "dry_run": args.dry_run,
        "injected_template": getattr(args, "injected_template", None),
        "endpoint_api": getattr(args, "endpoint_api", None),
        "definitions": library.revisions(),
        "definitions_sha256": hashlib.sha256(json.dumps(
            library.revisions(), sort_keys=True).encode()).hexdigest(),
        "prompts_digest": prompts.registry_digest(),
        "context_tokens": args.context_tokens,
    }, ensure_ascii=False, indent=1, sort_keys=True) + "\n")
    with open(target / "terminal_audit.csv", "w", newline="") as fh:
        audit = scheduler.audit_rows()
        writer = csv.DictWriter(fh, fieldnames=list(audit[0]))
        writer.writeheader()
        for row in audit:
            writer.writerow({k: (json.dumps(v, ensure_ascii=False)
                                 if isinstance(v, list) else v)
                             for k, v in row.items()})
    return target


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--split", required=True)
    ap.add_argument("--alias", default="oss120")
    ap.add_argument("--cards", default="controlled/frozen_cards.json")
    ap.add_argument("--run-id", default=None)
    ap.add_argument("--patients", type=int, default=None,
                    help="只跑按患者键排序的前 N 位的全部住院(B01 试跑)")
    ap.add_argument("--measure", action="store_true", help="只做 T02 实长预检")
    ap.add_argument("--dry-run", action="store_true",
                    help="真实正文走完整链路,回复由本地桩给出")
    ap.add_argument("--arm", default="Z", choices=("Z", "D"),
                    help="Z=仅标签(正式基线);D=另要逐字引文(辅助对照)")
    ap.add_argument("--stub", default=None, choices=STUB_KINDS,
                    help="干跑回复的类型。缺省按臂选:Z 用 label,D 用 verbatim")
    ap.add_argument("--out", default=None, help="封存目录")
    ap.add_argument("--context-tokens", type=int, default=8192)
    ap.add_argument("--input-tokens", type=int, default=32768)
    ap.add_argument("--output-tokens", type=int, default=512)
    args = ap.parse_args()
    args.run_id = args.run_id or (f"{args.arm}-dry" if args.dry_run else args.arm)
    args.stub = args.stub or ("label" if args.arm == "Z" else "verbatim")

    root = load_root()
    library = load_cards(args.cards)
    library.covers(PHENOTYPES)
    rows = roster(root, args.split, patients=args.patients)
    print(f"{args.split}:{len(rows)} 份小结 × {len(PHENOTYPES)} 张卡 = "
          f"{len(rows) * len(PHENOTYPES)} 个任务")

    if args.measure:
        out = measure(root, args.split, library, rows,
                      context_tokens=args.context_tokens)
        print(json.dumps(out, ensure_ascii=False, indent=1))
        return 0

    keys = [d for d, _ in rows]
    manifest = build(
        scope=tuple(sorted(PHENOTYPES)),
        tasks=[(d, p, "ENABLED") for d in keys for p in sorted(PHENOTYPES)],
        patient_of=dict(rows),
        reference=references(root, keys, sorted(PHENOTYPES)),
        note_sha256=note_hashes(root, keys),
        meta={"dataset_version": os.environ.get("E01_DATASET_VERSION", "E01-v1"),
              "split": args.split, "scoring_version": "EvoPheno-v1.1",
              "reference_sha256": hashlib.sha256(
                  (root / "sealed" / "reference.csv").read_bytes()).hexdigest(),
              "baseline_run_id": args.run_id, "candidate_run_id": f"{args.run_id}-cand"})
    scheduler, tally = collect(root, args, library, rows, manifest)
    print("终态分布:", json.dumps(tally, ensure_ascii=False))
    if args.out:
        print("已封存 →", seal(scheduler, library, args, pathlib.Path(args.out)))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except DataError as err:
        print(f"拒绝:{err}", file=sys.stderr)
        sys.exit(1)
