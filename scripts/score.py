#!/usr/bin/env python3
"""独立评分。只读冻结预测、独立清单与受控参考,不发任何模型请求。

    # 单组
    python3 scripts/score.py --run $RUNS/z-oss120 --out z.metrics.json

    # 配对:候选与指定父版
    python3 scripts/score.py --run $RUNS/b0 --candidate $RUNS/e1 --out e1-vs-b0.json

    # Build / Val 另写逐例反馈(Test 拒绝)
    python3 scripts/score.py --run $RUNS/b0 --out b0.json --feedback
"""

import argparse
import csv
import datetime
import json
import os
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from evopheno import DataError, data, scoring                      # noqa: E402
from evopheno.core import fail                                     # noqa: E402


def load_run(run_dir):
    run_dir = pathlib.Path(run_dir)
    meta = json.loads((run_dir / "run.json").read_text())
    tasks = data.read_tasks(run_dir / "tasks.csv")
    return meta, tasks


def log_scoring(base, split, meta, args):
    """每次评分追加一行到受控区,用来披露 Test 的使用次数(docs 02)。返回此前同分区次数。"""
    path = base / "controlled" / "scoring_log.jsonl"
    prior = 0
    if path.exists():
        prior = sum(json.loads(line)["split"] == split
                    for line in path.read_text().splitlines() if line.strip())
    entry = {"at": datetime.datetime.now().isoformat(timespec="seconds"), "split": split,
             "run": meta["config"]["run_id"], "candidate": args.candidate,
             "out": str(pathlib.Path(args.out).resolve()), "feedback": args.feedback}
    old = os.umask(0o077)
    try:
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
    finally:
        os.umask(old)
    return prior


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--run", required=True)
    ap.add_argument("--candidate", default=None)
    ap.add_argument("--out", required=True)
    ap.add_argument("--feedback", action="store_true")
    ap.add_argument("--seed", type=int, default=20261219)
    ap.add_argument("--draws", type=int, default=10_000)
    args = ap.parse_args()

    base = data.root()
    meta, tasks = load_run(args.run)
    split = meta["config"]["split"]
    # 任务清单从受控名册独立重建,再与运行目录里的那份逐键比对(D2)
    docs = sorted({t["doc_key"] for t in tasks})
    rebuilt = data.expand(data.note_hashes(base, docs))
    if rebuilt != [dict(t) for t in tasks]:
        fail("运行目录里的 tasks.csv 与受控名册重建的清单不一致")
    owner = data.check_partition(list(csv.DictReader(open(base / "controlled" / "split.csv"))))
    if any(owner[d][1] != split for d in docs):
        fail(f"清单含不属于 {split} 的小结")
    patient_of = {d: owner[d][0] for d in docs}
    keys = [(t["doc_key"], t["phenotype"]) for t in tasks]
    reference = data.reference(base, keys)
    preds = scoring.load_predictions(pathlib.Path(args.run) / "predictions.csv", tasks,
                                     split=split)

    if args.candidate is None:
        rows = scoring.join(keys, preds, reference, patient_of)
        result = {"run": meta["config"]["run_id"], **scoring.score(rows),
                  "cost": scoring.cost(args.run)}
    else:
        cmeta, ctasks = load_run(args.candidate)
        if [dict(t) for t in ctasks] != [dict(t) for t in tasks]:
            fail("两组的任务清单不同,不能配对")
        cpreds = scoring.load_predictions(pathlib.Path(args.candidate) / "predictions.csv",
                                          tasks, split=split)
        rows = scoring.join_pair(keys, preds, cpreds, reference, patient_of)
        result = {"baseline_run": meta["config"]["run_id"],
                  "candidate_run": cmeta["config"]["run_id"],
                  "candidate_parent": cmeta["config"].get("parent_id"),
                  **scoring.paired(rows),
                  "bootstrap": scoring.bootstrap(rows, draws=args.draws, seed=args.seed),
                  "cost": {"baseline": scoring.cost(args.run),
                           "candidate": scoring.cost(args.candidate)}}
    scoring.write(args.out, result, split=split, rows=rows if args.feedback else None)
    prior = log_scoring(base, split, meta, args)
    print("已写入", args.out)
    if split == "test":
        print(f"注意:这是第 {prior + 1} 次对 Test 评分(记录在 controlled/scoring_log.jsonl)")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except DataError as err:
        print(f"拒绝:{err}", file=sys.stderr)
        sys.exit(1)
