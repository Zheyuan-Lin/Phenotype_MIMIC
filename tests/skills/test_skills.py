"""基础技能验收 —— 由 docs/EvoPheno_Skill_Fixtures_v1.json 驱动。

12 个 case 查原文坐标系与输出合同,7 条 trace 查事件记账。夹具自带 `mock_output`
与 `events`,所以**全部离线**,不调用任何模型。
"""

import json

import pytest

import fixture_path

from evopheno import DataError
from evopheno.runtime.ledger import replay
from evopheno.skills.text import all_units, context, coverage, digest, search, units
from evopheno.skills.validate import submit, validate

FIXTURE = fixture_path.find("EvoPheno_Skill_Fixtures_v1.json")
if FIXTURE is None:
    pytest.skip("找不到 EvoPheno_Skill_Fixtures_v1.json(docs/ 已被 gitignore)",
                allow_module_level=True)

DATA = json.loads(FIXTURE.read_text())
# 夹具自述 visible_ids「模拟实际视图」,所以在夹具侧 verified == visible。
# 这是**测试适配器补入的缺省字段**(§09 A02),生产侧 verified 只能由网关回填。
def _checked(case, **over):
    args = {"proposal": case["mock_output"], "raw": case["raw_note"],
            "visible_ids": case["visible_ids"], "no_mention": NO_MENTION,
            "verified_ids": case["visible_ids"]}
    args.update(over)
    return validate(args["proposal"], args["raw"], args["visible_ids"],
                    args["no_mention"], verified_ids=args["verified_ids"])

CASES = {c["case"]: c for c in DATA["cases"]}
TRACES = {t["name"]: t for t in DATA["traces"]}
NO_MENTION = DATA["definition_stub"]["no_mention"]


# ------------------------------------------------------------ 原文坐标系

@pytest.mark.parametrize("name", list(CASES))
def test_digest_rebuilt_from_raw_bytes(name):
    assert digest(CASES[name]["raw_note"]) == CASES[name]["sha256"]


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
    """`History of DVT.\\r\\n\\r\\nNo acute DVT.` 的第二个单元是 L0003,不是 L0002。"""
    raw = CASES["time_scope"]["raw_note"]
    assert [u["id"] for u in all_units(raw)] == ["L0001", "L0002", "L0003"]
    assert [u["id"] for u in units(raw)] == ["L0001", "L0003"]
    assert all_units(raw)[1]["text"] == ""


def test_offsets_are_bytes_not_characters():
    """`病史 β` 占 9 字节、4 个字符 —— 偏移必须是字节。"""
    raw = CASES["unicode"]["raw_note"]
    first = units(raw)[0]
    assert (first["start"], first["end"]) == (0, 9)
    assert len(first["text"]) == 4


def test_search_is_ascii_case_insensitive_and_does_not_overlap_itself():
    assert search("DVT vs DVT.", "dvt") == [("L0001", 0, 3), ("L0001", 7, 10)]
    assert search("aaaa", "aa") == [("L0001", 0, 2), ("L0001", 2, 4)]


def test_no_hit_returns_an_empty_set_not_a_label():
    assert search(CASES["full_absence"]["raw_note"], "DVT") == []


def test_coverage_separates_searched_from_read():
    raw = CASES["hidden_unit"]["raw_note"]
    partial = coverage(raw, ["L0001"])
    assert partial["complete"] is False and partial["unread"] == ["L0002"]
    assert coverage(raw, ["L0001", "L0002"])["complete"] is True


@pytest.mark.parametrize("call, match", [
    (lambda: context("Stable.", "L0009", 1), "不是非空单元"),
    (lambda: context("Stable.", "L0001", -1), "半径不能为负"),
    (lambda: search("Stable.", ""), "搜索词不能为空"),
])
def test_text_boundaries_raise(call, match):
    with pytest.raises(DataError, match=match):
        call()


# -------------------------------------------------------------- 输出合同

@pytest.mark.parametrize("name", list(CASES))
def test_validation_matches_fixture(name):
    case = CASES[name]
    state, code, _ = _checked(case)
    assert state == case["expected_final"]
    assert (code or "OK") == case["reason"]


def test_valid_quote_with_wrong_semantics_stays_positive():
    """证据存在与结论正确分开报告 —— 校验器禁止看正确答案。"""
    case = CASES["valid_quote_wrong_semantics"]
    state, code, spans = _checked(case)
    assert (state, code) == ("POS", None)
    assert spans == [("L0001", 0, 7)]          # "No DVT." 逐字唯一定位


def test_visibility_is_checked_before_the_quote():
    """`hidden_unit` 的引文在 L0002 里逐字存在,但 L0002 不在视野内。

    次序反了会报 BAD_QUOTE,让人以为模型抄错了字。
    """
    case = CASES["hidden_unit"]
    assert _checked(case, visible_ids=["L0001"])[1] == "OUT_OF_VIEW"
    assert _checked(case, visible_ids=["L0001", "L0002"],
                    verified_ids=["L0001", "L0002"])[0] == "POS"


def test_no_mention_policy_is_enforced():
    case = CASES["full_absence"]
    assert _checked(case, no_mention="NEG")[0] == "NEG"
    assert _checked(case, no_mention="UNKNOWN")[1] == "POLICY"
    with pytest.raises(DataError, match="未提及政策非法"):
        _checked(case, no_mention="NO")


def test_no_mention_needs_verified_not_merely_visible():
    """§03.3:展示过不等于确认发给模型且未截断。覆盖未知时一律 PARTIAL_ABSENCE。"""
    case = CASES["full_absence"]
    assert _checked(case, verified_ids=None)[1] == "PARTIAL_ABSENCE"
    assert _checked(case, verified_ids=[])[1] == "PARTIAL_ABSENCE"


def test_conflict_needs_two_distinct_locations():
    raw = CASES["conflict"]["raw_note"]
    twice = {"label": "UNKNOWN", "basis": "CONFLICT",
             "evidence": [{"unit": "L0001", "quote": "DVT listed."},
                          {"unit": "L0001", "quote": "DVT listed."}]}
    assert validate(twice, raw, ["L0001", "L0002"], NO_MENTION,
                    verified_ids=["L0001", "L0002"])[1] == "MISSING_EVIDENCE"


@pytest.mark.parametrize("proposal", [
    "not a dict",
    {"label": "POS", "basis": "NO_MENTION", "evidence": []},      # 组合不在表内
    {"label": "POS", "basis": "SUPPORT", "evidence": "x"},        # evidence 非列表
    {"label": "POS", "basis": "SUPPORT", "evidence": [{"unit": "L0001"}]},
    {"label": "POS", "basis": "SUPPORT",
     "evidence": [{"unit": "L0001", "quote": ""}]},
])
def test_schema_rejects_malformed_proposals(proposal):
    assert validate(proposal, "Stable.", ["L0001"], NO_MENTION,
                    verified_ids=["L0001"])[1] == "SCHEMA"


def test_submit_returns_repairable_errors_to_the_agent():
    """合同错误在还有修正机会时返回给 Agent,没机会了才落 FAIL(§2.4)。

    尝试结果与终态分列:还能修时 `final_state` 是 None,终结时才是 FAIL,
    错误码始终留在 `error_code` 里 —— 错误码**不占用 final_state**。
    """
    case = CASES["wrong_line"]
    args = (case["mock_output"], case["raw_note"], case["visible_ids"], NO_MENTION)
    assert submit(*args, repairable=True, verified_ids=case["visible_ids"]) == {
        "final_state": None, "outcome": "BAD_QUOTE", "error_code": "BAD_QUOTE",
        "evidence": [], "terminal": False,
        # 提案标签照样回传 —— 结构被拒不代表读不出模型提了什么(审查 2026-12-19)
        "proposed_label": "POS"}
    last = submit(*args, repairable=False, verified_ids=case["visible_ids"])
    assert last["terminal"] is True
    assert (last["final_state"], last["error_code"]) == ("FAIL", "BAD_QUOTE")
    good = CASES["time_scope"]
    assert submit(good["mock_output"], good["raw_note"], good["visible_ids"],
                  NO_MENTION,
                  verified_ids=good["visible_ids"])["terminal"] is True


# -------------------------------------------------------------- 事件记账

@pytest.mark.parametrize("name", list(TRACES))
def test_trace_accounting_matches_fixture(name):
    trace = TRACES[name]
    got = replay(trace["events"], trace["request_cap"])
    for field, want in trace["expected"].items():
        assert got[field] == want, f"{name}.{field}"


def test_retry_is_a_subset_not_an_extra_send():
    trace = TRACES["retry_same_logical_step"]
    got = replay(trace["events"], trace["request_cap"])
    assert got["requests"] == 2 and got["retries"] == 1


def test_budget_is_shared_across_branches():
    """`shared_cap` 的上限是 2,父一次子一次就用完 —— 不能靠委派绕开。"""
    trace = TRACES["shared_cap"]
    assert replay(trace["events"], 2)["final_state"] == "FAIL"
    over = trace["events"][:2] + [dict(trace["events"][0], request_id="r9")]
    with pytest.raises(DataError, match="超出上限"):
        replay(over, 2)


def test_only_the_parent_may_commit_and_only_once():
    base = [{"kind": "model", "role": "parent", "step": 1, "request_id": "r1"}]
    with pytest.raises(DataError, match="子任务只能返回意见"):
        replay(base + [{"kind": "submit", "actor": "child", "outcome": "POS"}], 8)
    twice = base + [{"kind": "submit", "actor": "parent", "outcome": "POS"},
                    {"kind": "submit", "actor": "parent", "outcome": "NEG"}]
    with pytest.raises(DataError, match="首个有效提交锁定该行"):
        replay(twice, 8)


def test_replaying_a_committed_task_does_not_double_count():
    trace = TRACES["resume_committed"]
    once = replay(trace["events"][:2], trace["request_cap"])
    again = replay(trace["events"], trace["request_cap"])
    assert once["requests"] == again["requests"] == 1
    assert once["submission_attempts"] == again["submission_attempts"] == 1


def test_late_child_result_costs_but_does_not_change_the_answer():
    trace = TRACES["late_child"]
    got = replay(trace["events"], trace["request_cap"])
    assert got["final_state"] == "NEG" and got["late_child_results"] == 1
    assert got["child_requests"] == 2


def test_cache_hit_is_a_local_event_with_zero_requests():
    events = [{"kind": "cache_hit"},
              {"kind": "submit", "actor": "parent", "outcome": "NEG"}]
    got = replay(events, 8)
    assert got["requests"] == 0 and got["cache_hits"] == 1


@pytest.mark.parametrize("events, match", [
    ([{"kind": "teleport"}], "事件类型未知"),
    ([{"kind": "model", "role": "parent"}], "缺 request_id"),
    ([{"kind": "model", "role": "parent", "request_id": "r1"}], "没有产生终态"),
    ([{"kind": "model", "role": "parent", "request_id": "r1"},
      {"kind": "model", "role": "parent", "request_id": "r1"}], "request_id 重复"),
    ([{"kind": "submit", "actor": "parent", "outcome": "WAT"}], "提交结果未知"),
    ([{"kind": "terminal_failure", "actor": "child", "reason": "BUDGET"}],
     "不能写任务级失败"),
    ([{"kind": "terminal_failure", "reason": "VIBES"}], "技术失败原因非法"),
    ([{"kind": "read_existing_commit"}], "没有已提交结果可读"),
])
def test_ledger_boundaries_raise(events, match):
    with pytest.raises(DataError, match=match):
        replay(events, 8)
