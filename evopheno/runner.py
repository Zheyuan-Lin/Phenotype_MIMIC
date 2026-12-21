"""Runner: task list + configuration -> one final state per task.

Run directory (outside the repo, owner-only):

    run.json         configuration, input digests, endpoint fingerprints
    tasks.csv        task keys expanded from the roster
    events.jsonl     every request, reply and tool call
    results.jsonl    one final state per task, appended by a single writer
    predictions.csv  exported once every task has a final state

Resume: a task with a final state is skipped; a task with `sent` but no final state
was sent without a reply and stops the run until checked; anything else runs.
"""

import asyncio
import csv
import json
import os
import socket

from . import data, prompts
from .skills import tools as skill_tools
from .core import FINAL_STATES, fail
from .client import ContextExceeded
from .task import Budget, BudgetExhausted, Context, TaskInput

PREDICTION_FIELDS = ("run_id", "split", "doc_key", "phenotype", "final_state",
                     "note_sha256")


def _key(row):
    return row["doc_key"], row["phenotype"]


def read_jsonl(path):
    """Strict line-by-line parse; a corrupt or half-written line is refused, never skipped."""
    if not path.exists():
        return []
    blob = path.read_bytes()
    if blob and not blob.endswith(b"\n"):
        fail(f"{path.name} ends with a half-written line; inspect it before resuming")
    rows = []
    for n, line in enumerate(blob.decode("utf-8").splitlines(), 1):
        try:
            rows.append(json.loads(line))
        except json.JSONDecodeError:
            fail(f"{path.name} line {n} is corrupt; inspect it before resuming")
    return rows


class Writer:
    """Append-only, fsync per line."""

    def __init__(self, path):
        self._fh = open(path, "a", encoding="utf-8")

    def __call__(self, row):
        self._fh.write(json.dumps(row, ensure_ascii=False, default=str) + "\n")
        self._fh.flush()
        os.fsync(self._fh.fileno())

    def close(self):
        self._fh.close()


def manifest(config, tasks, library, clients, criteria=None, opinions=None):
    """run.json content; a resume must match it exactly."""
    return {"config": config.record(), "config_digest": config.digest(),
            "tasks_sha256": data.sha256(json.dumps(tasks, sort_keys=True)),
            "k": len(tasks),
            "cards": library.digest(), "prompts": prompts.digest(),
            "tools": skill_tools.digest(config.skills),
            "criteria": criteria["digest"] if criteria else None,
            "opinions": opinions,
            "endpoints": {role: c.endpoint.fingerprint() for role, c in clients.items()}}


def state(out_dir, tasks):
    """-> (finished keys, keys sent without a final state)."""
    expected = {_key(t) for t in tasks}
    done = {}
    for row in read_jsonl(out_dir / "results.jsonl"):
        key = _key(row)
        if key not in expected:
            fail(f"results has a key outside the task list: {key}")
        if key in done:
            fail(f"results has two final states for {key}")
        if row["final_state"] not in FINAL_STATES:
            fail(f"{key}: invalid final state {row['final_state']!r}")
        done[key] = row
    sent = {_key(e) for e in read_jsonl(out_dir / "events.jsonl") if e["kind"] == "sent"}
    return done, sent - set(done)


class Lock:
    """One writer per run directory. The lock records host and pid, so a lock left by a
    killed process on this host is taken over instead of blocking the resume."""

    def __init__(self, out_dir):
        self.path = out_dir / ".lock"

    def __enter__(self):
        me = f"{socket.gethostname()} {os.getpid()}"
        try:
            fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            host, _, pid = self.path.read_text().partition(" ")
            if host != socket.gethostname() or _alive(pid):
                fail(f"{self.path} is held by {host} pid {pid}; a run directory allows "
                     "one writer (delete the lock only if that process is gone)")
            self.path.write_text(me)
            return self
        os.write(fd, me.encode())
        os.close(fd)
        return self

    def __exit__(self, *_):
        self.path.unlink(missing_ok=True)


def _alive(pid):
    try:
        os.kill(int(pid), 0)
    except (ValueError, ProcessLookupError):
        return False
    except PermissionError:
        return True
    return True


async def run(config, tasks, *, load_note, library, clients, strategy, out_dir,
              criteria=None, opinions=None, resolve_unanswered=False, workers=None):
    """Run the remaining tasks and return final-state counts.

    `load_note(doc_key, sha256)` checks the hash; `criteria` is the loaded S10 set;
    `opinions` are arbitrate's source fingerprints. `resolve_unanswered` records tasks
    sent without a reply as FAIL(INTERRUPTED) after a manual check; nothing is resent.
    """
    out_dir = data.guard_output(out_dir)
    with data.private_files():
        return await _run(config, tasks, load_note=load_note, library=library,
                          clients=clients, strategy=strategy, out_dir=out_dir,
                          criteria=criteria, opinions=opinions,
                          resolve_unanswered=resolve_unanswered, workers=workers)


async def _run(config, tasks, *, load_note, library, clients, strategy, out_dir,
               criteria, opinions, resolve_unanswered, workers):
    expected = manifest(config, tasks, library, clients, criteria, opinions)
    run_json = out_dir / "run.json"
    if run_json.exists():
        if json.loads(run_json.read_text()) != json.loads(json.dumps(expected)):
            fail("run.json differs from this configuration or input; use a new run_id")
    else:
        run_json.write_text(json.dumps(expected, ensure_ascii=False, indent=1) + "\n")
        data.write_tasks(out_dir / "tasks.csv", tasks)

    with Lock(out_dir):
        done, unanswered = state(out_dir, tasks)
        results = Writer(out_dir / "results.jsonl")
        events = Writer(out_dir / "events.jsonl")
        try:
            if unanswered and not resolve_unanswered:
                fail(f"{len(unanswered)} tasks were sent without a final state; check the "
                     "service logs, then rerun with --resolve-unanswered")
            for key in sorted(unanswered):
                row = next(t for t in tasks if _key(t) == key)
                results(_result(config, row, "FAIL", "INTERRUPTED", None))
                done[key] = True

            pending = [t for t in tasks if _key(t) not in done]
            queue = asyncio.Queue()
            for row in pending:
                queue.put_nowait(row)

            async def worker():
                while not queue.empty():
                    row = queue.get_nowait()
                    results(await _one(config, row, load_note, library, clients,
                                       strategy, events, criteria))

            n = workers or max(1, config.concurrency * 2)
            jobs = [asyncio.create_task(worker()) for _ in range(n)]
            try:
                await asyncio.gather(*jobs)
            except BaseException:
                for job in jobs:
                    job.cancel()
                await asyncio.gather(*jobs, return_exceptions=True)
                raise
        finally:
            results.close()
            events.close()

    done, _ = state(out_dir, tasks)
    if len(done) == len(tasks):
        export(config, tasks, done, out_dir / "predictions.csv")
    counts = {}
    for row in done.values():
        counts[row["final_state"]] = counts.get(row["final_state"], 0) + 1
    return counts


async def _one(config, row, load_note, library, clients, strategy, events, criteria):
    task = TaskInput(doc_key=row["doc_key"], phenotype=row["phenotype"],
                     card=library.read(row["phenotype"]),
                     note=load_note(row["doc_key"], row["note_sha256"]),
                     criteria=(criteria or {}).get("phenotypes", {}).get(row["phenotype"]))
    budget = Budget(config.budget)
    ctx = Context(task, clients, budget, events, skills=config.skills,
                  decoding=config.decoding, prompt_block=config.prompt_block)
    try:
        outcome = await strategy(task, ctx)
        final, reason, detail = outcome.final_state, outcome.reason, outcome.detail
    except BudgetExhausted:
        final, reason, detail = "FAIL", "BUDGET", None
    except ContextExceeded:
        final, reason, detail = "FAIL", "CONTEXT", None
    return _result(config, row, final, reason, budget, detail)


def _result(config, row, final, reason, budget, detail=None):
    return {"run_id": config.run_id, "doc_key": row["doc_key"],
            "phenotype": row["phenotype"], "note_sha256": row["note_sha256"],
            "final_state": final, "reason": reason, "detail": detail,
            "usage": budget.record() if budget else None}


def export(config, tasks, done, path):
    """predictions.csv: exactly one row per task, in task-list order."""
    with open(path, "w", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=PREDICTION_FIELDS)
        writer.writeheader()
        for row in tasks:
            writer.writerow({"run_id": config.run_id, "split": config.split,
                             "doc_key": row["doc_key"], "phenotype": row["phenotype"],
                             "final_state": done[_key(row)]["final_state"],
                             "note_sha256": row["note_sha256"]})
