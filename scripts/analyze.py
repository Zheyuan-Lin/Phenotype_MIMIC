#!/usr/bin/env python3
"""Offline analysis of finished runs; no model requests. Build and Val only.

    # pairwise complementarity matrix + oracle upper bound
    python3 scripts/analyze.py complement --run gemma=$RUNS/z-build/gemma31 \\
        --run med=$RUNS/z-build/med27 --run oss=$RUNS/z-build/oss120 --out $RUNS/an/complement.json

    # majority vote (C0 / C1) paired against a named baseline
    python3 scripts/analyze.py vote --name C0 --baseline gemma --run gemma=... --run med=... \\
        --run oss=... --out $RUNS/an/C0.metrics.json

    # B1 skill telemetry and corrections split by advanced-skill use (descriptive)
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

    Every run must share split, task list and cards.
    """
    dirs = {}
    for spec in specs:
        name, sep, path = spec.partition("=")
        if not sep or not name or name in dirs:
            fail(f"--run must be a unique name=dir, got {spec!r}")
        dirs[name] = pathlib.Path(path)
    metas = {n: json.loads((d / "run.json").read_text()) for n, d in dirs.items()}
    first = next(iter(metas.values()))
    for name, meta in metas.items():
        for field in ("tasks_sha256", "cards"):
            if meta[field] != first[field]:
                fail(f"{name}: {field} differs from the other runs")
        if meta["config"]["split"] != first["config"]["split"]:
            fail(f"{name}: split differs from the other runs")
    split = first["config"]["split"]
    if split == "test":
        fail("Test is not used for offline combination or selection")
    tasks = data.read_tasks(next(iter(dirs.values())) / "tasks.csv")
    preds = {n: scoring.load_predictions(d / "predictions.csv", tasks, split=split)
             for n, d in dirs.items()}
    return split, tasks, dirs, preds


def inputs(args, base, tasks, split):
    """Read the reference and log the read immediately."""
    keys, reference, patient_of, _ = data.scoring_inputs(base, tasks, split)
    scoring.log_scoring(base, {"split": split, "analysis": args.cmd,
                               "out": str(pathlib.Path(args.out).resolve())})
    return keys, reference, patient_of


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
    keys, reference, _ = inputs(args, base, tasks, split)
    pairs = {f"{a}->{b}": ensemble.complementarity(preds[a], preds[b], reference)
             for a, b in itertools.permutations(preds, 2)}
    return split, {"runs": list(preds), "pairs": pairs,
                   "oracle": ensemble.oracle(preds, reference),
                   "note": "a->b: how often b is right when a is wrong (rescue) "
                           "and wrong when a is right (harm)"}


def vote(args, base):
    split, tasks, _, preds = load_runs(args.run)
    if args.baseline not in preds:
        fail(f"--baseline {args.baseline!r} is not among --run")
    keys, reference, patient_of = inputs(args, base, tasks, split)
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
    keys, reference, patient_of = inputs(args, base, tasks, split)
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
    print("wrote", args.out)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except DataError as err:
        print(f"refused: {err}", file=sys.stderr)
        sys.exit(1)
