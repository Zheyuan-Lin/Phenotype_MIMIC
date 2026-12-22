"""Runner: dispatch, resume, export and isolation of each task."""

import asyncio
import json
import os

import pytest

from conftest import FakeEndpoint, client, config, user_payload, write_root
from evopheno import DataError, data, runner, scoring, strategies
from evopheno.core import ConfigBlocked

DOCS = [("d1", "p1", "build"), ("d2", "p1", "build"), ("d3", "p2", "build")]


def prepare(tmp_path, *, reference=None):
    base = write_root(tmp_path / "root", DOCS, reference=reference)
    docs = data.roster(base, "build")
    tasks = data.expand(data.note_hashes(base, [d for d, _ in docs]))
    return base, tasks


def go(base, tasks, library, fake, out, cfg=None, *, concurrency=4, **kw):
    cfg = cfg or config()
    c = client(fake, concurrency=concurrency)
    return asyncio.run(runner.run(
        cfg, tasks, load_note=lambda d, h: data.read_note(base, d, h), library=library,
        clients={"main": c}, strategy=strategies.build(cfg), out_dir=out, **kw)), c


def by_note(body):
    """Reply 1 only when its own note carries the d2 marker."""
    lines = user_payload(body)["note"]
    return '{"label": 1}' if any("MARK-d2" in l["text"] for l in lines) else '{"label": 0}'


def results(out):
    return {(r["doc_key"], r["phenotype"]): r["final_state"]
            for r in runner.read_jsonl(out / "results.jsonl")}


def test_serial_and_concurrent_agree_and_respect_limit(tmp_path, library):
    base, tasks = prepare(tmp_path)
    serial, _ = go(base, tasks, library, FakeEndpoint(by_note), tmp_path / "s",
                   concurrency=1, workers=1)
    fake = FakeEndpoint(by_note, delay=0.002)
    parallel, c = go(base, tasks, library, fake, tmp_path / "p", concurrency=3, workers=12)
    assert serial == parallel == {"0": 32, "1": 16}
    assert results(tmp_path / "s") == results(tmp_path / "p")
    assert 1 < c.peak_in_flight <= 3
    # no cross-task leakage: each request carries only its own note
    for body in fake.bodies:
        marks = {l["text"].split()[0] for l in user_payload(body)["note"] if "MARK-" in l["text"]}
        assert len(marks) == 1


def test_export_is_exact_and_scorable(tmp_path, library):
    base, tasks = prepare(tmp_path, reference={("d2", "hfref"): 1})
    go(base, tasks, library, FakeEndpoint(by_note), tmp_path / "r")
    preds = scoring.load_predictions(tmp_path / "r" / "predictions.csv", tasks, split="build")
    keys = [(t["doc_key"], t["phenotype"]) for t in tasks]
    s = scoring.score(scoring.join(keys, preds, data.reference(base, keys),
                                   {"d1": "p1", "d2": "p1", "d3": "p2"}))
    assert s["k"] == 48 and s["complete"] and s["by_phenotype"]["hfref"]["tp"] == 1
    assert s["by_phenotype"]["sle"]["fp"] == 1
    assert len((tmp_path / "r" / "run.json").read_text()) > 0
    assert data.read_tasks(tmp_path / "r" / "tasks.csv") == tasks


def test_interrupt_before_send_resumes(tmp_path, library):
    base, tasks = prepare(tmp_path)
    out = tmp_path / "r"
    go(base, tasks[:10], library, FakeEndpoint(), out)      # run part of the list
    # resuming needs the same config and task list; a different list is refused
    with pytest.raises(DataError, match="run.json"):
        go(base, tasks, library, FakeEndpoint(), out)


def test_resume_paths(tmp_path, library):
    base, tasks = prepare(tmp_path)
    out = tmp_path / "r"
    calls = {"n": 0}

    def crash_after(body):
        calls["n"] += 1
        if calls["n"] == 5:
            raise KeyboardInterrupt            # interrupted after sending, before the reply
        return '{"label": 0}'

    with pytest.raises(KeyboardInterrupt):
        go(base, tasks, library, FakeEndpoint(crash_after), out, concurrency=1, workers=1)
    done = results(out)
    assert len(done) == 4 and not (out / ".lock").exists()

    # sent without a reply: stop for a check, never resend
    fake = FakeEndpoint()
    with pytest.raises(DataError, match="service logs"):
        go(base, tasks, library, fake, out)
    assert fake.bodies == []

    # recorded as FAIL(INTERRUPTED); the rest continue; finished tasks are not resent
    counts, _ = go(base, tasks, library, fake, out, resolve_unanswered=True)
    assert counts == {"0": 47, "FAIL": 1} and len(fake.bodies) == 48 - 5
    rows = runner.read_jsonl(out / "results.jsonl")
    assert [r["reason"] for r in rows if r["final_state"] == "FAIL"] == ["INTERRUPTED"]

    # rerunning a finished run skips everything
    again = FakeEndpoint()
    go(base, tasks, library, again, out)
    assert again.bodies == []


def test_changed_config_duplicate_and_half_line_are_refused(tmp_path, library):
    base, tasks = prepare(tmp_path)
    out = tmp_path / "r"
    go(base, tasks, library, FakeEndpoint(), out)
    with pytest.raises(DataError, match="run.json"):
        go(base, tasks, library, FakeEndpoint(), out, config(decoding={"temperature": 0.7}))

    path = out / "results.jsonl"
    blob = path.read_bytes()
    first = blob.split(b"\n")[0]
    path.write_bytes(blob + first + b"\n")
    with pytest.raises(DataError, match="two final states"):
        go(base, tasks, library, FakeEndpoint(), out)
    path.write_bytes(blob + b'{"doc_key": "d1"')
    with pytest.raises(DataError, match="half-written"):
        go(base, tasks, library, FakeEndpoint(), out)


def test_single_writer_lock(tmp_path, library):
    base, tasks = prepare(tmp_path)
    out = tmp_path / "r"
    out.mkdir()
    (out / ".lock").write_text("123")
    with pytest.raises(DataError, match="one writer"):
        go(base, tasks, library, FakeEndpoint(), out)


def test_config_blocked_stops_the_run(tmp_path, library):
    base, tasks = prepare(tmp_path)
    fake = FakeEndpoint(lambda body: {"model": "other", "choices": [
        {"message": {"content": '{"label": 0}'}, "finish_reason": "stop"}]})
    with pytest.raises(ConfigBlocked):
        go(base, tasks, library, fake, tmp_path / "r", concurrency=1, workers=1)
    assert results(tmp_path / "r") == {}


def test_hidden_labels_and_order_do_not_change_inputs(tmp_path, library):
    base, tasks = prepare(tmp_path, reference={("d1", "sle"): 1})
    fake_a = FakeEndpoint(by_note)
    go(base, tasks, library, fake_a, tmp_path / "a", concurrency=1, workers=1)

    # permute hidden labels and missing positions, shuffle task order
    base_b = write_root(tmp_path / "root_b", DOCS,
                        reference={("d3", "sle"): 1, ("d2", "hfref"): None})
    fake_b = FakeEndpoint(by_note)
    go(base_b, list(reversed(tasks)), library, fake_b, tmp_path / "b",
       config(run_id="T2"), concurrency=1, workers=1)
    key = lambda b: json.dumps(b, sort_keys=True)
    assert sorted(map(key, fake_a.bodies)) == sorted(map(key, fake_b.bodies))
    assert results(tmp_path / "a") == results(tmp_path / "b")


def test_no_reference_or_cross_task_content_reaches_the_model(tmp_path, library):
    secret = "SECRET-7731"
    base, tasks = prepare(tmp_path)
    with open(base / "sealed" / "reference.csv", "a") as fh:
        fh.write(f"{secret},sle,1,1\n")
    os.environ["EVO_TOKEN_TEST"] = secret
    try:
        fake = FakeEndpoint()
        go(base, tasks, library, fake, tmp_path / "r")
    finally:
        del os.environ["EVO_TOKEN_TEST"]
    for body in fake.bodies:
        text = json.dumps(body)
        assert secret not in text
        for forbidden in ("p1", "p2", "build", "doc_key", "patient", "split", "run_id"):
            assert f'"{forbidden}"' not in text
    events = (tmp_path / "r" / "events.jsonl").read_text()
    assert secret not in events
    d1 = [b for b in fake.bodies if "MARK-d1" in json.dumps(b)]
    assert all("MARK-d2" not in json.dumps(b) for b in d1)


def test_test_split_requires_frozen_config():
    with pytest.raises(DataError, match="freezing"):
        config(split="test")
    assert config(split="test", frozen=True).split == "test"


def test_zeroshot_config_cannot_open_tools():
    with pytest.raises(DataError, match="no tools"):
        config(skills=["search_note"])
    with pytest.raises(DataError, match="at most one request"):
        config(budget={"model_requests": 2})


def test_outputs_cannot_land_in_the_repo(tmp_path, library):
    from evopheno.data import REPO
    base, tasks = prepare(tmp_path)
    with pytest.raises(DataError, match="inside the repo"):
        go(base, tasks, library, FakeEndpoint(), REPO / "runs" / "leak")
    assert not (REPO / "runs" / "leak").exists()
    with pytest.raises(DataError, match="inside the repo"):
        scoring.write(REPO / "metrics.json", {}, split="build")


def test_run_outputs_are_owner_only(tmp_path, library):
    import stat
    base, tasks = prepare(tmp_path)
    out = tmp_path / "r"
    go(base, tasks, library, FakeEndpoint(), out)
    assert stat.S_IMODE(out.stat().st_mode) == 0o700
    for name in ("events.jsonl", "results.jsonl", "run.json", "tasks.csv", "predictions.csv"):
        assert stat.S_IMODE((out / name).stat().st_mode) == 0o600, name


def test_a_note_that_does_not_fit_fails_only_its_own_tasks(tmp_path, library):
    """A note that does not fit fails its own tasks; the run continues."""
    base, tasks = prepare(tmp_path)

    async def count(endpoint, body):
        return 10**6 if "MARK-d2" in json.dumps(body) else 100

    cfg = config()
    c = client(FakeEndpoint(), count=count)
    counts = asyncio.run(runner.run(
        cfg, tasks, load_note=lambda d, h: data.read_note(base, d, h), library=library,
        clients={"main": c}, strategy=strategies.build(cfg), out_dir=tmp_path / "r"))
    assert counts == {"0": 32, "FAIL": 16}
    rows = runner.read_jsonl(tmp_path / "r" / "results.jsonl")
    assert {r["reason"] for r in rows if r["final_state"] == "FAIL"} == {"CONTEXT"}
    assert {r["doc_key"] for r in rows if r["final_state"] == "FAIL"} == {"d2"}
    events = runner.read_jsonl(tmp_path / "r" / "events.jsonl")
    assert sum(e["kind"] == "not_sent" and e["first_turn"] for e in events) == 16


def test_arbitrate_records_opinions_and_refuses_a_changed_one(tmp_path, library):
    base, tasks = prepare(tmp_path)
    opinions = {"primary": {(t["doc_key"], t["phenotype"]): "1" for t in tasks},
                "reviewer": {(t["doc_key"], t["phenotype"]): "1" for t in tasks}}
    cfg = config(strategy="arbitrate", opinions={"primary": "p", "reviewer": "r"},
                 seed=1)
    prints = {"primary": {"predictions_sha256": "a"}, "reviewer": {"predictions_sha256": "b"}}

    def once(p):
        c = client(FakeEndpoint())
        return asyncio.run(runner.run(
            cfg, tasks, load_note=lambda d, h: data.read_note(base, d, h), library=library,
            clients={"main": c}, strategy=strategies.build(cfg, opinions),
            out_dir=tmp_path / "r", opinions=p)), c

    counts, c = once(prints)
    assert counts == {"1": 48} and c.peak_in_flight == 0          # all agree: no requests
    assert json.loads((tmp_path / "r" / "run.json").read_text())["opinions"] == prints
    changed = {**prints, "reviewer": {"predictions_sha256": "c"}}
    with pytest.raises(DataError, match="run.json"):
        once(changed)


def test_tool_usage_is_derived_from_the_logs(tmp_path, library):
    base, tasks = prepare(tmp_path)
    replies = {}

    def script(body):
        key = json.dumps(user_payload(body)["definition"]["phenotype"])
        n = replies[key] = replies.get(key, 0) + 1
        if user_payload(body)["definition"]["phenotype"] == "hfref" and n % 2:
            return '{"action": "discover_evidence", "args": {"concepts": ["patient"]}}'
        return '{"action": "submit", "args": {"label": 0}}'

    cfg = config(strategy="agent", skills=["search_note", "discover_evidence"],
                 budget={"model_requests": 4, "tool_steps": 3})
    go(base, tasks, library, FakeEndpoint(script), tmp_path / "r", cfg, concurrency=1)
    usage = scoring.tool_usage(tmp_path / "r")
    hfref = sum(t["phenotype"] == "hfref" for t in tasks)
    assert usage["calls_by_name"] == {"discover_evidence": hfref}
    assert usage["tasks_using_advanced"] == hfref
    assert usage["calls_by_phenotype"] == {"hfref": {"discover_evidence": hfref}}
    assert usage["turns"] == {"1": len(tasks) - hfref, "2": hfref}
    assert scoring.cost(tmp_path / "r")["tool_calls_by_name"] == {"discover_evidence": hfref}


def test_a_lock_left_by_a_dead_process_on_this_host_is_taken_over(tmp_path, library):
    import socket
    import subprocess
    base, tasks = prepare(tmp_path)
    out = tmp_path / "r"
    out.mkdir()
    dead = subprocess.Popen(["true"])
    dead.wait()
    (out / ".lock").write_text(f"{socket.gethostname()} {dead.pid}")
    counts, _ = go(base, tasks, library, FakeEndpoint(), out)
    assert sum(counts.values()) == len(tasks) and not (out / ".lock").exists()
    (out / ".lock").write_text(f"{socket.gethostname()} {os.getpid()}")     # alive
    with pytest.raises(DataError, match="one writer"):
        go(base, tasks, library, FakeEndpoint(), out)


def test_fail_reasons_are_counted(tmp_path, library):
    base, tasks = prepare(tmp_path)
    go(base, tasks, library, FakeEndpoint(lambda body: "not a label"), tmp_path / "r")
    assert scoring.fail_reasons(tmp_path / "r") == {"PARSE": len(tasks)}


def test_changed_tool_descriptions_refuse_a_resume(tmp_path, library, monkeypatch):
    import dataclasses
    from evopheno.skills import tools
    base, tasks = prepare(tmp_path)
    cfg = config(strategy="agent", skills=["search_note"],
                 budget={"model_requests": 2, "tool_steps": 1})
    submit = FakeEndpoint(lambda body: '{"action": "submit", "args": {"label": 0}}')
    go(base, tasks[:4], library, submit, tmp_path / "r", cfg)
    changed = dataclasses.replace(tools.TOOLS["search_note"], purpose="different text")
    monkeypatch.setitem(tools.TOOLS, "search_note", changed)
    with pytest.raises(DataError, match="run.json"):
        go(base, tasks[:4], library, submit, tmp_path / "r", cfg)


def test_telemetry_counts_tool_errors_and_s10_claims(tmp_path):
    out = tmp_path / "r"
    out.mkdir()
    row = {"doc_key": "d1", "phenotype": "hfref"}
    s10 = {"criteria": [{"kind": "positive_rule", "status": "met", "conflict": False},
                        {"kind": "time_window", "status": "unresolved", "conflict": True}]}
    events = [{**row, "kind": "tool", "tool": "search_note", "observation": {"error": "x"}},
              {**row, "kind": "tool", "tool": "verify_criteria", "observation": s10},
              {**row, "kind": "not_sent", "first_turn": False}]
    (out / "events.jsonl").write_text("".join(json.dumps(e) + "\n" for e in events))
    (out / "results.jsonl").write_text(json.dumps(
        {**row, "final_state": "0", "reason": None, "detail": {"turns": 3}}) + "\n")
    usage = scoring.tool_usage(out)
    assert usage["errors_by_name"] == {"search_note": 1}
    assert usage["s10_claims"] == {"positive_rule:met": 1, "time_window:unresolved": 1,
                                   "conflict": 1}
    cost = scoring.cost(out)
    assert cost["tool_errors_by_name"] == {"search_note": 1}
    assert cost["not_sent_later_turn"] == 1 and cost["not_sent_first_turn"] == 0


def test_log_scoring_appends_and_counts_by_split(tmp_path):
    (tmp_path / "controlled").mkdir()
    assert scoring.log_scoring(tmp_path, {"split": "build"}) == 0
    assert scoring.log_scoring(tmp_path, {"split": "build"}) == 1
    assert scoring.log_scoring(tmp_path, {"split": "val"}) == 0
    assert oct((tmp_path / "controlled" / "scoring_log.jsonl").stat().st_mode)[-3:] == "600"


def test_a_symlink_cannot_route_outputs_into_the_repo(tmp_path, library):
    from evopheno.data import REPO
    link = tmp_path / "looks-outside"
    link.symlink_to(REPO)
    base, tasks = prepare(tmp_path)
    with pytest.raises(DataError, match="inside the repo"):
        go(base, tasks, library, FakeEndpoint(), link / "runs" / "leak")
    assert not (REPO / "runs" / "leak").exists()
