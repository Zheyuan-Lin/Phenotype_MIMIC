"""The scripts end to end on a synthetic controlled area: score, analyze, B2 opinion loading."""

import importlib.util
import json
import os
import pathlib
import subprocess
import sys

import pytest

from conftest import FakeEndpoint
from evopheno import DataError
from test_runner import config, go, prepare

ROOT = pathlib.Path(__file__).resolve().parents[1]


def script(name, *args, base):
    env = {**os.environ, "EVOPHENO_DATA_ROOT": str(base)}
    return subprocess.run([sys.executable, str(ROOT / "scripts" / name), *map(str, args)],
                          env=env, capture_output=True, text=True)


@pytest.fixture
def runs(tmp_path, library):
    base, tasks = prepare(tmp_path)
    out = tmp_path / "runs"
    go(base, tasks, library, FakeEndpoint(lambda body: '{"label": 1}'), out / "A",
       config(run_id="A"))
    go(base, tasks, library, FakeEndpoint(lambda body: '{"label": 0}'), out / "B",
       config(run_id="B"))
    agent_cfg = config(run_id="G", strategy="agent", skills=["search_note"],
                       budget={"model_requests": 3, "tool_steps": 2})
    def agent_reply(body):
        # an invalid first tool call, then submit: every task logs one tool error
        return ('{"action": "search_note", "args": {"queries": []}}' if len(body["messages"]) == 2
                else '{"action": "submit", "args": {"label": 0}}')
    go(base, tasks, library, FakeEndpoint(agent_reply), out / "G", agent_cfg)
    return base, tasks, out


def test_score_reports_fail_reasons_and_agent_telemetry(runs):
    base, _, out = runs
    done = script("score.py", "--run", out / "G", "--out", out / "G.metrics.json", base=base)
    assert done.returncode == 0, done.stderr
    metrics = json.loads((out / "G.metrics.json").read_text())
    assert metrics["fail_reasons"] == {}
    assert metrics["cost"]["tool_errors_by_name"] == {"search_note": metrics["k"]}
    assert metrics["tools"]["errors_by_name"] == {"search_note": metrics["k"]}


def test_analyze_complement_vote_and_skills(runs):
    base, tasks, out = runs
    an = out / "an"
    done = script("analyze.py", "complement", "--run", f"a={out / 'A'}", "--run",
                  f"b={out / 'B'}", "--out", an / "c.json", base=base)
    assert done.returncode == 0, done.stderr
    pairs = json.loads((an / "c.json").read_text())["pairs"]
    # reference is all 0: A (all 1) is always wrong and B (all 0) always rescues it
    assert pairs["a->b"]["p_b_right_given_a_wrong"] == 1.0
    assert pairs["b->a"]["a_wrong"] == 0

    done = script("analyze.py", "vote", "--name", "V", "--baseline", "a", "--run",
                  f"a={out / 'A'}", "--run", f"b={out / 'B'}", "--run", f"g={out / 'G'}",
                  "--draws", 200, "--out", an / "V.metrics.json", base=base)
    assert done.returncode == 0, done.stderr
    assert (an / "V.predictions.csv").exists()
    assert json.loads((an / "V.metrics.json").read_text())["candidate"]["correct"] == len(tasks)

    done = script("analyze.py", "skills", "--run", out / "G", "--parent", out / "B",
                  "--out", an / "s.json", base=base)
    assert done.returncode == 0, done.stderr
    log = (base / "controlled" / "scoring_log.jsonl").read_text().splitlines()
    assert [json.loads(line)["analysis"] for line in log] == ["complement", "vote", "skills"]


def test_analyze_refuses_runs_on_different_cards(runs):
    base, _, out = runs
    meta = json.loads((out / "B" / "run.json").read_text())
    meta["cards"] = "different"
    (out / "B" / "run.json").write_text(json.dumps(meta))
    done = script("analyze.py", "complement", "--run", f"a={out / 'A'}", "--run",
                  f"b={out / 'B'}", "--out", out / "an" / "c.json", base=base)
    assert done.returncode == 1 and "cards" in done.stderr


def test_b2_opinions_load_by_run_id_and_are_fingerprinted(runs, library):
    base, tasks, out = runs
    spec = importlib.util.spec_from_file_location("run_script", ROOT / "scripts" / "run.py")
    run_script = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(run_script)
    cfg = config(strategy="arbitrate", opinions={"primary": "A", "reviewer": "B"}, seed=1)
    opinions, prints = run_script.load_opinions(cfg, tasks, library, out)
    assert set(opinions["primary"].values()) == {"1"} and set(opinions["reviewer"].values()) == {"0"}
    assert prints["primary"]["run_id"] == "A" and len(prints["reviewer"]["predictions_sha256"]) == 64
    with pytest.raises(DataError, match="tasks_sha256"):
        run_script.load_opinions(cfg, tasks[:-1], library, out)


def test_score_creates_its_output_directory_and_logs_before_writing(runs):
    base, _, out = runs
    done = script("score.py", "--run", out / "A", "--candidate", out / "B",
                  "--out", out / "new" / "dir" / "p.json", base=base)
    assert done.returncode == 0, done.stderr
    assert (out / "new" / "dir" / "p.json").exists()
    assert len((base / "controlled" / "scoring_log.jsonl").read_text().splitlines()) == 1


def test_an_agent_run_uses_every_skill_end_to_end(tmp_path, library):
    from evopheno.skills import criteria
    from evopheno.skills.tools import TOOLS
    base, tasks = prepare(tmp_path)
    loaded = criteria.load(criteria.derive(library), library)
    steps = ['{"action": "search_note", "args": {"queries": ["patient"]}}',
             '{"action": "read_context", "args": {"anchor": "L0002", "radius": 1}}',
             '{"action": "discover_evidence", "args": {"concepts": ["patient"]}}',
             '{"action": "analyze_events", "args": {"items": [{"line": "L0002", "event": "seen",'
             ' "subject": "patient", "temporality": "admission", "assertion": "confirmed",'
             ' "status": "active"}]}}',
             '{"action": "verify_criteria", "args": {}}',
             '{"action": "submit", "args": {"label": 0}}']

    def reply(body):
        return steps[(len(body["messages"]) - 2) // 2]
    cfg = config(run_id="ALL", strategy="agent", skills=sorted(TOOLS), criteria="c.json",
                 budget={"model_requests": 6, "tool_steps": 5})
    go(base, tasks, library, FakeEndpoint(reply), tmp_path / "r", cfg, criteria=loaded)
    events = [json.loads(line) for line in (tmp_path / "r" / "events.jsonl").read_text().splitlines()]
    tools = [e for e in events if e["kind"] == "tool"]
    assert {e["tool"] for e in tools} == set(TOOLS)
    assert not [e for e in tools if "error" in e["observation"]]
    results = [json.loads(line) for line in (tmp_path / "r" / "results.jsonl").read_text().splitlines()]
    assert {r["final_state"] for r in results} == {"0"}


def test_a_model_failure_is_exported_as_fail_and_scored_as_an_error(tmp_path, library):
    import urllib.error
    base, tasks = prepare(tmp_path)
    gateway = urllib.error.HTTPError("http://localhost/svc", 504, "gateway", {}, None)
    out = tmp_path / "runs" / "F"
    go(base, tasks, library, FakeEndpoint(lambda body: gateway), out, config(run_id="F"))
    rows = (out / "predictions.csv").read_text().splitlines()[1:]
    assert len(rows) == len(tasks) and all(",FAIL," in row for row in rows)
    done = script("score.py", "--run", out, "--out", tmp_path / "runs" / "F.metrics.json", base=base)
    assert done.returncode == 0, done.stderr
    metrics = json.loads((tmp_path / "runs" / "F.metrics.json").read_text())
    assert metrics["fail_reasons"] == {"SERVER_ERROR": len(tasks)}
    assert metrics["accuracy"] is None and metrics["correct_over_n"] == 0.0
    assert metrics["scope"]["full_split"] is True


def test_a_paired_score_reports_what_differs_besides_the_change(runs):
    base, _, out = runs
    meta = json.loads((out / "B" / "run.json").read_text())
    meta["cards"] = "revised"
    (out / "B" / "run.json").write_text(json.dumps(meta))
    done = script("score.py", "--run", out / "A", "--candidate", out / "B",
                  "--out", out / "p.json", base=base)
    assert done.returncode == 0, done.stderr
    paired = json.loads((out / "p.json").read_text())
    assert paired["differences"] == ["cards"] and paired["controlled"] is False
    assert "bootstrap_all_tasks" in paired


def test_a_subset_must_hold_every_note_of_its_patients(tmp_path):
    from evopheno import data
    base, tasks = prepare(tmp_path)          # p1 has d1 and d2, p2 has d3
    only_d1 = [t for t in tasks if t["doc_key"] == "d1"]
    with pytest.raises(DataError, match="only some of their notes"):
        data.scoring_inputs(base, only_d1, "build")
    whole_p2 = [t for t in tasks if t["doc_key"] == "d3"]
    *_, scope = data.scoring_inputs(base, whole_p2, "build")
    assert scope["full_split"] is False and scope["patients"] == 1


def test_endpoint_differences_are_judged_by_model_and_context_only(runs):
    base, _, out = runs
    meta = json.loads((out / "B" / "run.json").read_text())
    meta["endpoints"]["main"]["template"] = "chat.v3"          # an older fingerprint field
    (out / "B" / "run.json").write_text(json.dumps(meta))
    script("score.py", "--run", out / "A", "--candidate", out / "B", "--out", out / "p.json",
           base=base)
    assert json.loads((out / "p.json").read_text())["differences"] == []
    meta["endpoints"]["main"]["model"] = "another-model"
    (out / "B" / "run.json").write_text(json.dumps(meta))
    script("score.py", "--run", out / "A", "--candidate", out / "B", "--out", out / "p.json",
           base=base)
    paired = json.loads((out / "p.json").read_text())
    assert paired["differences"] == ["endpoints"] and paired["controlled"] is False
