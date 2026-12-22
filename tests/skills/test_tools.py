"""Skill functions: skills never return a label."""

import pytest

from conftest import card
from evopheno import DataError
from evopheno.skills.tools import TOOLS
from evopheno.task import TaskInput

NOTE = ("PAST MEDICAL HISTORY:\nHistory of DVT in 2019.\nMother had DVT.\n\n"
        "HOSPITAL COURSE:\nLE duplex negative for DVT this admission.\n"
        "LVEF was 40% on echo.\n")

HFREF = {"criteria": [
    {"id": "hfref.I", "kind": "positive_rule",
     "text": "Heart failure and LVEF of 40% or less."},
    {"id": "hfref.L", "kind": "insufficient_alone", "text": "A low EF alone."},
    {"id": "hfref.T", "kind": "time_window", "text": "Use this note."}]}


def task(criteria=None):
    return TaskInput("d1", "hfref", card("hfref"), NOTE, criteria=criteria)


def run(name, args, criteria=None):
    return TOOLS[name].run(task(criteria), args)


def test_every_tool_declares_purpose_and_risks():
    for tool in TOOLS.values():
        assert tool.purpose and tool.corrects and tool.risks and tool.args


def test_s8_groups_by_section_and_keeps_both_mentions():
    out = run("discover_evidence", {"concepts": ["dvt"]})
    sections = out["sections"]
    assert set(sections) == {"PAST MEDICAL HISTORY", "HOSPITAL COURSE"}
    texts = [l["text"] for lines in sections.values() for l in lines]
    assert "History of DVT in 2019." in texts and "Mother had DVT." in texts
    assert any("negative" in t for t in texts)
    assert "label" not in out


def test_s8_last_line_and_numbers():
    out = run("discover_evidence", {"concepts": ["LVEF"]})
    line = out["sections"]["HOSPITAL COURSE"][0]
    assert line["text"] == "LVEF was 40% on echo." and line["numbers"][0]["value"] == 40.0


def test_s8_no_hit_is_not_absence():
    out = run("discover_evidence", {"concepts": ["warfarin"]})
    assert out["matched_lines"] == 0 and "not absent" in out["note"]


def test_s9_keeps_history_and_negative_side_by_side():
    lines = {u["text"]: u["id"] for u in task().units}
    items = [
        {"line": lines["History of DVT in 2019."], "event": "DVT", "subject": "patient",
         "temporality": "historical", "assertion": "confirmed", "status": "resolved"},
        {"line": lines["LE duplex negative for DVT this admission."], "event": "DVT",
         "subject": "patient", "temporality": "admission", "assertion": "negated",
         "status": "unknown"},
        {"line": lines["Mother had DVT."], "event": "DVT", "subject": "family",
         "temporality": "unknown", "assertion": "confirmed", "status": "unknown"},
    ]
    out = run("analyze_events", {"items": items})
    assert [e["assertion"] for e in out["events"]] == ["confirmed", "negated", "confirmed"]
    assert out["events"][2]["text"] == "Mother had DVT."


@pytest.mark.parametrize("item,needle", [
    ({"line": "L9999", "event": "x", "subject": "patient", "temporality": "unknown",
      "assertion": "unknown", "status": "unknown"}, "does not exist"),
    ({"line": "L0002", "event": "x", "subject": "neighbour", "temporality": "unknown",
      "assertion": "unknown", "status": "unknown"}, "subject"),
])
def test_s9_rejects_unknown_lines_and_vocab(item, needle):
    with pytest.raises(DataError, match=needle):
        run("analyze_events", {"items": [item]})


def test_s10_files_claims_without_deciding():
    out = run("verify_criteria", {"claims": [
        {"criterion_id": "hfref.I", "status": "met", "lines": ["L0007"]}]}, criteria=HFREF)
    row = {r["criterion_id"]: r for r in out["criteria"]}
    assert row["hfref.I"]["status"] == "met" and row["hfref.I"]["lines"] == {"met": ["L0007"]}
    assert row["hfref.L"]["status"] == "unresolved"             # unclaimed is not the same as not met
    assert row["hfref.L"]["kind"] == "insufficient_alone"
    assert "never decides the label" in out["note"]
    assert "label" not in out


def test_s10_conflicting_claims_keep_both_sides():
    out = run("verify_criteria", {"claims": [
        {"criterion_id": "hfref.I", "status": "met", "lines": ["L0007"]},
        {"criterion_id": "hfref.I", "status": "not_met", "lines": ["L0002"]}]},
        criteria=HFREF)
    row = out["criteria"][0]
    assert row["status"] == "unresolved" and row["conflict"] is True
    assert row["lines"] == {"met": ["L0007"], "not_met": ["L0002"]}


def test_s10_without_frozen_criteria_refuses():
    with pytest.raises(DataError, match="frozen"):
        run("verify_criteria", {})


def test_s10_rejects_unknown_criterion():
    with pytest.raises(DataError, match="unknown criterion"):
        run("verify_criteria", {"claims": [{"criterion_id": "x", "status": "met"}]},
            criteria=HFREF)


def test_s10_rejects_old_statuses_and_missing_lines():
    with pytest.raises(DataError, match="status"):
        run("verify_criteria", {"claims": [{"criterion_id": "hfref.I",
                                            "status": "supported"}]}, criteria=HFREF)
    with pytest.raises(DataError, match="do not exist"):
        run("verify_criteria", {"claims": [{"criterion_id": "hfref.I", "status": "met",
                                            "lines": ["L9999"]}]}, criteria=HFREF)


def test_search_terms_are_limited_in_number_and_length():
    with pytest.raises(DataError, match="at most 12"):
        run("search_note", {"queries": ["a"] * 13})
    with pytest.raises(DataError, match="60 characters"):
        run("search_note", {"queries": ["x" * 61]})


@pytest.mark.parametrize("tool,arg", [("search_note", "queries"), ("discover_evidence", "concepts")])
@pytest.mark.parametrize("bad", [[1], [None], [""], [["nested"]], [{"a": 1}]])
def test_non_string_terms_are_refused_not_crashing(tool, arg, bad):
    with pytest.raises(DataError, match="non-empty string"):
        run(tool, {arg: bad})


GARBAGE = [{}, {"queries": 5}, {"concepts": [1, 2]}, {"anchor": ["L1"], "radius": "2"},
           {"anchor": None}, {"items": [1]}, {"items": [{"line": 1}]},
           {"claims": [{"criterion_id": "hfref.I", "status": "met", "lines": [{"x": 1}]}]},
           {"claims": "met"}, {"radius": True, "anchor": "L0001"}]


@pytest.mark.parametrize("name", sorted(TOOLS))
@pytest.mark.parametrize("args", GARBAGE)
def test_any_bad_arguments_become_an_observation(name, args):
    from evopheno.task import Budget, Context
    ctx = Context(task(HFREF), {}, Budget({"model_requests": 1, "tool_steps": 1,
                                           "input_tokens": 1, "output_tokens": 1}),
                  lambda event: None, skills=tuple(TOOLS))
    observation = ctx.tool(name, args, step="t")
    assert isinstance(observation, dict) and "label" not in observation
