#!/usr/bin/env python3
"""Run one experiment configuration.

    # count every first-turn input with the endpoint tokenizer; no prediction requests
    python3 scripts/run.py --config configs/z-gemma31-build.json --out $RUNS/x --measure

    # real run; rerun the same command to resume
    python3 scripts/run.py --config configs/z-gemma31-build.json --out $RUNS/Z-gemma31-build

--out must be outside the repo (events.jsonl holds note text). Endpoints come from
EVO_<ALIAS>_{MODEL,ROUTE,CONTEXT} and EVO_ALLOWED_HOSTS. Only aggregates are printed.
"""

import argparse
import asyncio
import hashlib
import json
import pathlib
import signal
import statistics
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from evopheno import DataError, data, prompts, runner, scoring, strategies  # noqa: E402
from evopheno.client import Client, endpoint_from_env                 # noqa: E402
from evopheno.config import RunConfig                                # noqa: E402
from evopheno.skills import criteria as _criteria                    # noqa: E402
from evopheno.skills.definitions import load_library                 # noqa: E402
from evopheno.task import TaskInput                                  # noqa: E402

PROMPT_ROLE = {"zeroshot": "zeroshot", "agent": "agent", "arbitrate": "adjudicate"}


def make_clients(config):
    """One Client per endpoint alias, shared by every role that uses it."""
    by_alias, clients = {}, {}
    for role, alias in config.models.items():
        if alias not in by_alias:
            by_alias[alias] = Client(endpoint_from_env(alias), concurrency=config.concurrency)
        clients[role] = by_alias[alias]
    return clients


async def measure(tasks, base, library, client, config, *, width=16):
    """Token count of every first-turn input; prints progress every 500 tasks."""
    max_tokens = config.decoding.get("max_tokens", 256)
    role = PROMPT_ROLE[config.strategy]
    notes, sizes, over = {}, [], 0
    sem = asyncio.Semaphore(width)

    async def one(row):
        if row["doc_key"] not in notes:
            notes[row["doc_key"]] = data.read_note(base, row["doc_key"], row["note_sha256"])
        task = TaskInput(row["doc_key"], row["phenotype"], library.read(row["phenotype"]),
                         notes[row["doc_key"]])
        body = {"model": client.endpoint.model,
                "messages": prompts.single(role, task, config.prompt_block)}
        async with sem:
            return await client._count(client.endpoint, body)

    for start in range(0, len(tasks), 500):
        batch = await asyncio.gather(*(one(r) for r in tasks[start:start + 500]))
        sizes += batch
        over += sum(n + max_tokens > client.endpoint.context_tokens for n in batch)
        print(f"  counted {len(sizes)}/{len(tasks)}, over the limit {over}", flush=True)
    sizes.sort()
    return {"tasks": len(sizes), "median": statistics.median(sizes),
            "p95": sizes[int(0.95 * (len(sizes) - 1))], "max": sizes[-1],
            "context_tokens": client.endpoint.context_tokens,
            "output_reserve": max_tokens, "over_limit": over}


def load_opinions(config, tasks, library, runs_root):
    """Arbitrate's two opinions: finished runs on the same split, tasks and cards.

    Returns (opinions, fingerprints). Opinions are predictions; no reference is read.
    """
    want = {"split": config.split,
            "tasks_sha256": data.sha256(json.dumps(tasks, sort_keys=True)),
            "cards": library.digest()}
    opinions, prints = {}, {}
    for role, path in sorted(config.opinions.items()):
        # a bare run id is looked up next to this run, so a pilot reads pilot opinions
        run_dir = pathlib.Path(path) if "/" in path else runs_root / path
        meta = json.loads((run_dir / "run.json").read_text())
        got = {"split": meta["config"]["split"], "tasks_sha256": meta["tasks_sha256"],
               "cards": meta["cards"]}
        for field, value in want.items():
            if got[field] != value:
                raise DataError(f"opinion {role} ({path}) has a different {field}")
        raw = (run_dir / "predictions.csv").read_bytes()
        opinions[role] = scoring.load_predictions(run_dir / "predictions.csv", tasks,
                                                  split=config.split)
        prints[role] = {"run_id": meta["config"]["run_id"],
                        "config_digest": meta["config_digest"],
                        "predictions_sha256": hashlib.sha256(raw).hexdigest()}
    return opinions, prints


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--config", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--patients", type=int, default=None,
                    help="pilot: every admission of the first N patients by key")
    ap.add_argument("--measure", action="store_true")
    ap.add_argument("--resolve-unanswered", action="store_true",
                    help="after checking the service logs, record tasks sent without a "
                         "reply as FAIL(INTERRUPTED)")
    args = ap.parse_args()

    # scancel and the SLURM time limit send SIGTERM; treat it like Ctrl-C so writers
    # close and the lock is released.
    signal.signal(signal.SIGTERM, signal.default_int_handler)
    config = RunConfig.load(json.loads(pathlib.Path(args.config).read_text()))
    base = data.root()
    data.check_sealed(base)
    library = load_library(base / config.cards)
    criteria = None
    if config.criteria:
        criteria = _criteria.load(json.loads((base / config.criteria).read_text()), library)

    docs = data.roster(base, config.split, patients=args.patients)
    tasks = data.expand(data.note_hashes(base, [d for d, _ in docs]))
    library.covers({t["phenotype"] for t in tasks})
    clients = make_clients(config)
    print(f"{config.split}: {len(docs)} notes, {len(tasks)} tasks")

    if args.measure:
        print(json.dumps(asyncio.run(measure(tasks, base, library, clients["main"], config)),
                         indent=1))
        return 0

    opinions = prints = None
    if config.strategy == "arbitrate":
        opinions, prints = load_opinions(config, tasks, library,
                                          pathlib.Path(args.out).expanduser().resolve().parent)
    counts = asyncio.run(runner.run(
        config, tasks, load_note=lambda d, h: data.read_note(base, d, h),
        library=library, clients=clients, strategy=strategies.build(config, opinions),
        out_dir=args.out, criteria=criteria, opinions=prints,
        resolve_unanswered=args.resolve_unanswered))
    print("final states:", json.dumps(counts))
    print("peak in flight:", json.dumps({r: c.peak_in_flight for r, c in clients.items()}))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except DataError as err:
        print(f"refused: {err}", file=sys.stderr)
        sys.exit(1)
