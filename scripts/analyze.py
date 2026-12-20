#!/usr/bin/env python3
"""离线分析 —— 只组合已有运行的预测,不发模型请求。Build / Val 可用,Test 拒绝。

    # 两两互补矩阵 + Oracle 上限
    python3 scripts/analyze.py complement --run gemma=$RUNS/z-build/gemma31 \\
        --run med=$RUNS/z-build/med27 --run oss=$RUNS/z-build/oss120 --out $RUNS/an/complement.json

    # 多数投票(C0 / C1),与指定基线配对比较
    python3 scripts/analyze.py vote --name C0 --baseline gemma --run gemma=... --run med=... \\
        --run oss=... --out $RUNS/an/C0.metrics.json

    # B1 相对 B0 的技能遥测与纠错拆分(描述性)
    python3 scripts/analyze.py skills --run $RUNS/B1-gemma31-build \\
        --parent $RUNS/B0-gemma31-build --out $RUNS/an/B1-skills.json
"""

import argparse
import csv
import itertools
import json
import os
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from evopheno import DataError, data, scoring                      # noqa: E402
from evopheno.core import fail                                     # noqa: E402
from evopheno.runner import PREDICTION_FIELDS                      # noqa: E402
from evopheno.scoring import ensemble, report                     # noqa: E402


def load_runs(specs):
    """name=dir … → (split, tasks, {name: dir}, {name: predictions})。

    所有运行必须同分区、同清单、同定义卡,否则拒绝组合。
    """
    dirs = {}
    for spec in specs:
        name, sep, path = spec.partition("=")
        if not sep or not name or name in dirs:
            fail(f"--run 应为不重复的 name=dir,收到 {spec!r}")
        dirs[name] = pathlib.Path(path)
    metas = {n: json.loads((d / "run.json").read_text()) for n, d in dirs.items()}
    first = next(iter(metas.values()))
    for name, meta in metas.items():
        for field in ("tasks_sha256", "cards"):
            if meta[field] != first[field]:
                fail(f"{name} 的 {field} 与其他运行不同,不能组合")
        if meta["config"]["split"] != first["config"]["split"]:
            fail(f"{name} 的分区与其他运行不同")
    split = first["config"]["split"]
    if split == "test":
        fail("Test 不做离线组合与选择分析")
    tasks = data.read_tasks(next(iter(dirs.values())) / "tasks.csv")
    preds = {n: scoring.load_predictions(d / "predictions.csv", tasks, split=split)
             for n, d in dirs.items()}
    return split, tasks, dirs, preds


def _write_predictions(path, run_id, split, tasks, preds):
    old = os.umask(0o077)
    try:
        with open(path, "w", newline="") as fh:
            writer = csv.DictWriter(fh, fieldnames=PREDICTION_FIELDS)
            writer.writeheader()
            for t in tasks:
                writer.writerow({"run_id": run_id, "split": split,
                                 "doc_key": t["doc_key"], "phenotype": t["phenotype"],
                                 "final_state": preds[(t["doc_key"], t["phenotype"])],
                                 "note_sha256": t["note_sha256"]})
    finally:
        os.umask(old)


def complement(args, base):
    split, tasks, _, preds = load_runs(args.run)
    keys, reference, _ = data.scoring_inputs(base, tasks, split)
    pairs = {f"{a}->{b}": ensemble.complementarity(preds[a], preds[b], reference)
             for a, b in itertools.permutations(preds, 2)}
    return split, {"runs": list(preds), "pairs": pairs,
                   "oracle": ensemble.oracle(preds, reference),
                   "note": "a->b: how often b is right when a is wrong (rescue) "
                           "and wrong when a is right (harm)"}


def vote(args, base):
    split, tasks, _, preds = load_runs(args.run)
    if args.baseline not in preds:
        fail(f"--baseline {args.baseline!r} 不在 --run 里")
    keys, reference, patient_of = data.scoring_inputs(base, tasks, split)
    voted = ensemble.majority(preds)
    out = pathlib.Path(args.out)
    _write_predictions(out.with_name(f"{args.name}.predictions.csv"), args.name, split,
                       tasks, voted)
    rows = scoring.join_pair(keys, preds[args.baseline], voted, reference, patient_of)
    return split, {"name": args.name, "voters": list(preds), "rule": ensemble.VOTE_RULE,
                   "baseline": args.baseline, **scoring.paired(rows),
                   "bootstrap": scoring.bootstrap(rows, draws=args.draws, seed=args.seed)}


def skills(args, base):
    split, tasks, dirs, preds = load_runs([f"parent={args.parent}", f"run={args.run}"])
    keys, reference, patient_of = data.scoring_inputs(base, tasks, split)
    rows = scoring.join_pair(keys, preds["parent"], preds["run"], reference, patient_of)
    used = report.tasks_using(dirs["run"])
    split_rows = {"used_advanced": [r for r in rows if (r["doc_key"], r["phenotype"]) in used],
                  "no_advanced": [r for r in rows
                                  if (r["doc_key"], r["phenotype"]) not in used]}
    def status(pred, gold):
        return "right" if pred != "FAIL" and int(pred) == gold else "wrong"

    breakdown = {}
    for name, group in split_rows.items():
        moves = {}
        for r in group:
            if r["gold"] is not None:
                m = f"{status(r['baseline'], r['gold'])}->{status(r['candidate'], r['gold'])}"
                moves[m] = moves.get(m, 0) + 1
        breakdown[name] = {"tasks": len(group), "transitions": moves,
                           "corrections": moves.get("wrong->right", 0),
                           "regressions": moves.get("right->wrong", 0)}
    return split, {"usage": scoring.tool_usage(dirs["run"]),
                   "vs_parent_by_advanced_use": breakdown,
                   "note": "descriptive: the model chose when to use tools, so these "
                           "groups differ in difficulty; not causal evidence"}


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("complement")
    c.add_argument("--run", action="append", required=True)
    v = sub.add_parser("vote")
    v.add_argument("--run", action="append", required=True)
    v.add_argument("--name", required=True)
    v.add_argument("--baseline", required=True)
    v.add_argument("--seed", type=int, default=20261219)
    v.add_argument("--draws", type=int, default=10_000)
    s = sub.add_parser("skills")
    s.add_argument("--run", required=True)
    s.add_argument("--parent", required=True)
    for p in (c, v, s):
        p.add_argument("--out", required=True)
    args = ap.parse_args()

    base = data.root()
    data.guard_output(pathlib.Path(args.out).expanduser().resolve().parent)
    split, result = {"complement": complement, "vote": vote, "skills": skills}[args.cmd](
        args, base)
    scoring.write(args.out, result, split=split)
    scoring.log_scoring(base, {"split": split, "analysis": args.cmd,
                               "out": str(pathlib.Path(args.out).resolve())})
    print("已写入", args.out)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except DataError as err:
        print(f"拒绝:{err}", file=sys.stderr)
        sys.exit(1)
