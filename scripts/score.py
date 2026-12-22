#!/usr/bin/env python3
"""Independent scoring of frozen predictions against the task list and sealed reference.

    # one run
    python3 scripts/score.py --run $RUNS/z-oss120 --out z.metrics.json

    # paired: candidate against its parent
    python3 scripts/score.py --run $RUNS/b0 --candidate $RUNS/e1 --out e1-vs-b0.json

    # per-example feedback for Build / Val (refused for Test)
    python3 scripts/score.py --run $RUNS/b0 --out b0.json --feedback
"""

import argparse
import json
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


def served(meta):
    return {role: (e.get("model"), e.get("context_tokens"))
            for role, e in (meta.get("endpoints") or {}).items()}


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
    data.guard_output(pathlib.Path(args.out).expanduser().resolve().parent)
    meta, tasks = load_run(args.run)
    split = meta["config"]["split"]
    keys, reference, patient_of, scope = data.scoring_inputs(base, tasks, split)
    # log the read as soon as it happens, so a later failure cannot leave it unrecorded
    prior = scoring.log_scoring(base, {
        "split": split, "run": meta["config"]["run_id"], "candidate": args.candidate,
        "out": str(pathlib.Path(args.out).resolve()), "feedback": args.feedback})
    preds = scoring.load_predictions(pathlib.Path(args.run) / "predictions.csv", tasks,
                                     split=split)

    if args.candidate is None:
        rows = scoring.join(keys, preds, reference, patient_of)
        result = {"run": meta["config"]["run_id"], "scope": scope, **scoring.score(rows),
                  "fail_reasons": scoring.fail_reasons(args.run),
                  "cost": scoring.cost(args.run)}
        if meta["config"]["skills"]:
            # agent runs carry their skill telemetry even without a parent to pair with
            result["tools"] = scoring.tool_usage(args.run)
    else:
        cmeta, ctasks = load_run(args.candidate)
        if [dict(t) for t in ctasks] != [dict(t) for t in tasks]:
            fail("the two runs have different task lists and cannot be paired")
        cpreds = scoring.load_predictions(pathlib.Path(args.candidate) / "predictions.csv",
                                          tasks, split=split)
        rows = scoring.join_pair(keys, preds, cpreds, reference, patient_of)
        # what differs besides the intended change; a card or model difference means the
        # pair is not a controlled comparison and is reported as preliminary
        differences = sorted(f for f in ("cards", "prompts", "tools", "criteria")
                             if meta.get(f) != cmeta.get(f))
        # endpoints are compared by what was served (model, context); older run.json files
        # carry extra fingerprint fields that do not change the request
        if served(meta) != served(cmeta):
            differences = sorted(differences + ["endpoints"])
        result = {"scope": scope, "differences": differences,
                  "controlled": not {"cards", "endpoints"} & set(differences),
                  "baseline_run": meta["config"]["run_id"],
                  "candidate_run": cmeta["config"]["run_id"],
                  "candidate_parent": cmeta["config"].get("parent_id"),
                  **scoring.paired(rows),
                  "bootstrap": scoring.bootstrap(rows, draws=args.draws, seed=args.seed),
                  "bootstrap_all_tasks": scoring.bootstrap(rows, draws=args.draws,
                                                           seed=args.seed, fail_as_error=True),
                  "cost": {"baseline": scoring.cost(args.run),
                           "candidate": scoring.cost(args.candidate)}}
    scoring.write(args.out, result, split=split, rows=rows if args.feedback else None)
    print("wrote", args.out)
    if split == "test":
        print(f"note: Test has now been scored {prior + 1} times (controlled/scoring_log.jsonl)")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except DataError as err:
        print(f"refused: {err}", file=sys.stderr)
        sys.exit(1)
