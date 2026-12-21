"""Cost summaries, skill telemetry, the scoring log and metrics.json.

Per-example feedback is written for Build and Val only; Test gets aggregates only.
"""

import collections
import datetime
import json
import os
import pathlib
import statistics

from ..core import fail

FEEDBACK_SPLITS = ("build", "val")

# The scorer depends only on core, so the repo root is taken here rather than from data.
_REPO = pathlib.Path(__file__).resolve().parents[2]


def _read_jsonl(path):
    path = pathlib.Path(path)
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def _pct(values, q):
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, int(q * len(ordered)))] if ordered else None


def cost(run_dir):
    """Every request that happened is costed; missing usage is reported as a rate, not 0."""
    events = _read_jsonl(pathlib.Path(run_dir) / "events.jsonl")
    replies = [e for e in events if e["kind"] == "reply"]
    sent = sum(e["kind"] == "sent" for e in events)
    missing = sum(e.get("input_tokens") is None or e.get("output_tokens") is None
                  for e in replies)
    per_task = {}
    for e in replies:
        key = (e["doc_key"], e["phenotype"])
        per_task[key] = per_task.get(key, 0) + (e.get("latency_ms") or 0)
    by_role = {}
    for e in replies:
        by_role[e["role"]] = by_role.get(e["role"], 0) + 1
    return {"requests_sent": sent, "replies": len(replies),
            "no_reply": sent - len(replies),
            "input_tokens": sum(e.get("input_tokens") or 0 for e in replies),
            "output_tokens": sum(e.get("output_tokens") or 0 for e in replies),
            "usage_missing": missing,
            "usage_missing_rate": missing / len(replies) if replies else None,
            "tool_calls": sum(e["kind"] == "tool" for e in events),
            "tool_calls_by_name": dict(collections.Counter(
                e["tool"] for e in events if e["kind"] == "tool")),
            "tool_errors_by_name": dict(collections.Counter(
                e["tool"] for e in events
                if e["kind"] == "tool" and "error" in (e.get("observation") or {}))),
            "requests_by_role": by_role,
            "task_latency_ms_median": statistics.median(per_task.values()) if per_task else None,
            "task_latency_ms_p95": _pct(per_task.values(), 0.95),
            "not_sent_first_turn": sum(e["kind"] == "not_sent" and bool(e.get("first_turn"))
                                       for e in events),
            "not_sent_later_turn": sum(e["kind"] == "not_sent" and not e.get("first_turn")
                                       for e in events),
            "comparable": missing == 0 and sent == len(replies)}


def fail_reasons(run_dir):
    """FAIL count by reason (CONTEXT, SERVER_ERROR, INTERRUPTED, ...), so infrastructure
    failures are reported apart from model failures."""
    return dict(collections.Counter(r["reason"] for r in _stream(
        pathlib.Path(run_dir) / "results.jsonl") if r["final_state"] == "FAIL"))


# The three skills B1 opens on top of B0.
ADVANCED = ("discover_evidence", "analyze_events", "verify_criteria")


def _stream(path):
    path = pathlib.Path(path)
    if path.exists():
        with open(path, encoding="utf-8") as fh:
            for line in fh:
                if line.strip():
                    yield json.loads(line)


def tasks_using(run_dir, names=ADVANCED):
    """Keys of tasks that called any of `names`."""
    return {(e["doc_key"], e["phenotype"]) for e in _stream(pathlib.Path(run_dir) / "events.jsonl")
            if e["kind"] == "tool" and e["tool"] in names}


def tool_usage(run_dir):
    """Skill telemetry derived from events.jsonl and results.jsonl; descriptive, not causal."""
    run_dir = pathlib.Path(run_dir)
    calls, errors, tokens = {}, collections.Counter(), {}
    s10 = collections.Counter()
    for e in _stream(run_dir / "events.jsonl"):
        key = (e["doc_key"], e["phenotype"])
        if e["kind"] == "tool":
            calls.setdefault(key, []).append(e["tool"])
            obs = e.get("observation") or {}
            if "error" in obs:
                errors[e["tool"]] += 1
            elif e["tool"] == "verify_criteria":
                for row in obs.get("criteria", ()):
                    s10[f"{row['kind']}:{row['status']}"] += 1
                    s10["conflict"] += bool(row.get("conflict"))
        elif e["kind"] == "reply":
            tokens[key] = tokens.get(key, 0) + (e.get("input_tokens") or 0)

    results = list(_stream(run_dir / "results.jsonl"))
    turns = collections.Counter((r.get("detail") or {}).get("turns") for r in results
                                if r["final_state"] != "FAIL")
    by_name = collections.Counter(t for seq in calls.values() for t in seq)
    by_phenotype = {}
    for (_, phenotype), seq in calls.items():
        row = by_phenotype.setdefault(phenotype, collections.Counter())
        row.update(seq)
    advanced = {k for k, seq in calls.items() if set(seq) & set(ADVANCED)}
    with_adv = [v for k, v in tokens.items() if k in advanced]
    without = [v for k, v in tokens.items() if k not in advanced]
    answered = sum(turns.values())
    return {"tasks": len(results),
            "tasks_using_any_tool": len(calls),
            "tasks_using_advanced": len(advanced),
            "first_turn_submit_rate": turns.get(1, 0) / answered if answered else None,
            "turns": {str(k): v for k, v in sorted(turns.items(), key=lambda kv: str(kv[0]))},
            "calls_by_name": dict(by_name),
            "errors_by_name": dict(errors),
            "error_rate_by_name": {n: errors[n] / by_name[n] for n in by_name},
            "calls_by_phenotype": {p: dict(c) for p, c in sorted(by_phenotype.items())},
            "top_sequences": [{"sequence": list(seq), "tasks": n} for seq, n in
                              collections.Counter(tuple(v) for v in calls.values())
                              .most_common(10)],
            "s10_claims": dict(s10),
            "input_tokens_median_with_advanced":
                statistics.median(with_adv) if with_adv else None,
            "input_tokens_median_without_advanced":
                statistics.median(without) if without else None,
            "note": "descriptive only; tool use is chosen by the model, not assigned"}


def log_scoring(base, entry):
    """Append one line to controlled/scoring_log.jsonl for every reference read.

    Returns how many earlier entries share this split (Test use is disclosed).
    """
    path = pathlib.Path(base) / "controlled" / "scoring_log.jsonl"
    prior = sum(e["split"] == entry["split"] for e in _stream(path))
    old = os.umask(0o077)
    try:
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps({"at": datetime.datetime.now().isoformat(timespec="seconds"),
                                 **entry}, ensure_ascii=False) + "\n")
    finally:
        os.umask(old)
    return prior


def write(out_path, result, *, split, rows=None):
    """Write <name>.metrics.json; for Build/Val also <name>.feedback.jsonl (per example)."""
    if rows is not None and split not in FEEDBACK_SPLITS:
        fail(f"{split}: no per-example feedback; Test gets aggregates only")
    out_path = pathlib.Path(out_path).expanduser().resolve()
    if out_path.parent == _REPO or _REPO in out_path.parents:
        fail(f"{out_path} is inside the repo; scoring outputs go to the controlled area")
    old = os.umask(0o077)
    try:
        out_path.write_text(json.dumps({"split": split, **result}, ensure_ascii=False,
                                       indent=1, sort_keys=True) + "\n")
        if rows is None:
            return out_path
        # named after the metrics file so several models in one directory do not collide
        feedback = out_path.with_name(out_path.name.split(".")[0] + ".feedback.jsonl")
        with open(feedback, "w", encoding="utf-8") as fh:
            for r in rows:
                fh.write(json.dumps({k: r[k] for k in r if k != "patient"},
                                    ensure_ascii=False) + "\n")
    finally:
        os.umask(old)
    return out_path
