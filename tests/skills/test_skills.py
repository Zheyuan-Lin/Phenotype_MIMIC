"""Note coordinates, driven by tests/fixtures/EvoPheno_Skill_Fixtures_v1.json.

Only the fixture's raw notes, line ids, byte offsets and search hits are used.
"""

import json
from pathlib import Path

import pytest

from evopheno import DataError
from evopheno.data import sha256
from evopheno.skills.text import all_units, context, search, units

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "EvoPheno_Skill_Fixtures_v1.json"
DATA = json.loads(FIXTURE.read_text())
CASES = {c["case"]: c for c in DATA["cases"]}


@pytest.mark.parametrize("name", list(CASES))
def test_digest_rebuilt_from_raw_bytes(name):
    assert sha256(CASES[name]["raw_note"]) == CASES[name]["sha256"]


@pytest.mark.parametrize("name", list(CASES))
def test_units_match_fixture(name):
    case = CASES[name]
    got = [{k: u[k] for k in ("id", "start", "end", "text")}
           for u in units(case["raw_note"])]
    assert got == case["expected_units"]


@pytest.mark.parametrize("name", list(CASES))
def test_search_hits_match_fixture(name):
    case = CASES[name]
    assert [list(h) for h in search(case["raw_note"], case["query_ascii"])] == \
        case["expected_hits"]


@pytest.mark.parametrize(
    "name", [n for n, c in CASES.items() if c["expected_context"]])
def test_context_radius_counts_non_empty_lines(name):
    case = CASES[name]
    want = case["expected_context"]
    assert context(case["raw_note"], want["anchor"], want["radius"]) == \
        want["expected_ids"]


def test_empty_lines_take_a_number_but_are_not_evidence_units():
    """In `History of DVT.\\r\\n\\r\\nNo acute DVT.` the second unit is L0003, not L0002."""
    raw = CASES["time_scope"]["raw_note"]
    assert [u["id"] for u in all_units(raw)] == ["L0001", "L0002", "L0003"]
    assert [u["id"] for u in units(raw)] == ["L0001", "L0003"]
    assert all_units(raw)[1]["text"] == ""


def test_offsets_are_bytes_not_characters():
    """The fixture's first line is 9 bytes but 4 characters; offsets are bytes."""
    raw = CASES["unicode"]["raw_note"]
    first = units(raw)[0]
    assert (first["start"], first["end"]) == (0, 9)
    assert len(first["text"]) == 4


def test_search_is_ascii_case_insensitive_and_does_not_overlap_itself():
    assert search("DVT vs DVT.", "dvt") == [("L0001", 0, 3), ("L0001", 7, 10)]
    assert search("aaaa", "aa") == [("L0001", 0, 2), ("L0001", 2, 4)]


def test_no_hit_returns_an_empty_set_not_a_label():
    assert search(CASES["full_absence"]["raw_note"], "DVT") == []


@pytest.mark.parametrize("call, match", [
    (lambda: context("Stable.", "L0009", 1), "not an evidence unit"),
    (lambda: context("Stable.", "L0001", -1), "must not be negative"),
    (lambda: search("Stable.", ""), "must not be empty"),
])
def test_text_boundaries_raise(call, match):
    with pytest.raises(DataError, match=match):
        call()
