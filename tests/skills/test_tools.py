"""S8–S10 技能函数 —— docs 04「三项临床技能候选」与 AG3。技能从不给标签。"""

import pytest

from conftest import card
from evopheno import DataError
from evopheno.skills.tools import TOOLS
from evopheno.task import TaskInput

NOTE = ("PAST MEDICAL HISTORY:\nHistory of DVT in 2019.\nMother had DVT.\n\n"
        "HOSPITAL COURSE:\nLE duplex negative for DVT this admission.\n"
        "LVEF was 40% on echo.\n")

HFREF = {"group": "ALL", "criteria": [
    {"id": "hfref.I1", "field": "inclusion", "text": "Documented hfref.", "threshold": None},
    {"id": "hfref.I2", "field": "inclusion", "text": "LVEF at most 40%",
     "threshold": {"metric": "LVEF", "op": "<=", "value": 40.0, "unit": "%"}}]}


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


@pytest.mark.parametrize("value,unit,want", [
    (40, "%", True), (39.5, "%", True), (40.5, "%", False), (40, "mmHg", None)])
def test_s10_threshold_on_and_around_the_boundary(value, unit, want):
    out = run("verify_criteria", {"claims": [
        {"criterion_id": "hfref.I2", "status": "supported", "lines": ["L0007"],
         "value": value, "unit": unit}]}, criteria=HFREF)
    row = {r["criterion_id"]: r for r in out["criteria"]}
    assert row["hfref.I2"]["arithmetic"]["satisfied"] is want
    assert row["hfref.I1"]["status"] == "unresolved"            # 未认领 ≠ 不满足
    assert "label" not in out


def test_s10_without_frozen_criteria_refuses():
    with pytest.raises(DataError, match="frozen"):
        run("verify_criteria", {})


def test_s10_rejects_unknown_criterion():
    with pytest.raises(DataError, match="unknown criterion"):
        run("verify_criteria", {"claims": [{"criterion_id": "x", "status": "supported"}]},
            criteria=HFREF)
