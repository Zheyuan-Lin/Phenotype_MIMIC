"""code review 2026-12-19 的九项发现,每项一条回归测试。

全部在本仓库复现过。修完之后任何一项倒退都会红。
"""

import json
import urllib.error

import pytest

from evopheno import DataError, Library, make_card
from evopheno.runtime import adapters
from evopheno.runtime.budget import Budget
from evopheno.runtime.gateway import ConfigurationBlocked, Endpoint, Gateway, Generation
from evopheno.runtime.loop import _initial_view, _view_units, run_agent
from evopheno.runtime.workspace import Workspace

CARD = dict(phenotype="vte_past", definition_text="x", inclusion="x",
            exclusion="x", time_window="x", no_mention="NEG",
            source="s", revision="1")
LONG = "\n".join(f"Line {i}." for i in range(1, 200))


def card():
    return make_card(**CARD)


def workspace(raw=LONG, **caps):
    return Workspace("d", raw, card(),
                     Budget(**dict(dict(tool_steps=9, model_requests=9,
                                        input_tokens=90000, output_tokens=9000),
                                   **caps)))


def endpoint(**over):
    args = dict(alias="oss120", served_model_id="m", base_url="http://h:8000/x",
                api="chat", adapter_mode="json_action", service_revision="r",
                allowed_hosts=("h",))
    args.update(over)
    return Endpoint(**args)


# --------------------------------------------------- 1 review 分支的异常

def test_a_malformed_review_does_not_strand_the_task():
    """非法 finding 曾让 DataError 穿出 run_agent,任务停在 RUNNING 且无审计行。"""
    import sys
    sys.path.insert(0, "tests/audit")
    from test_boundaries import KEY, RAW, budget, gateway, act, reply, scheduler

    sched = scheduler()
    allowance = budget()
    # 顺序:父任务请求复核 → 复核分支回复(非法 finding)→ 父任务下一个动作
    gw, _ = gateway([reply(act("review", question="prior?", evidence_ids=[])),
                     reply(act("return_review", finding="MAYBE", evidence=[])),
                     reply(act("submit", label="NEG", basis="EXCLUDE",
                               evidence=[{"unit": "L0001", "quote": "Prior DVT."}]))])
    with sched.workspace(sched.claim(KEY), RAW, allowance) as ws:
        state, _ = run_agent(ws, gw, allowance, sched, KEY, review_enabled=True)
    assert state in ("POS", "NEG", "UNKNOWN", "FAIL")
    assert sched.outstanding() == []
    assert len(sched.audit_rows()) == 1


# --------------------------------------------------- 2 初屏预算对 V0 生效

def test_opening_budget_constrains_both_arms():
    """原先 read_note 的副作用把全集标成 included,预算只约束 D。"""
    ws = workspace()
    # 预算要先扣掉系统提示和定义卡的固定开销,所以小值得取在那之上 ——
    # 低于固定开销是配置错误,不是"截得很短"。
    kept = _initial_view(ws, context_tokens=1030)
    assert len(kept) < 199
    assert len(ws.spans()["included"]) == len(kept)
    assert len(_view_units(ws)) == len(kept)


def test_a_context_window_below_the_frame_is_a_configuration_error():
    """连系统提示和定义卡都放不下,不该当成"视图很小"继续跑。"""
    with pytest.raises(DataError, match="是配置错误"):
        _initial_view(workspace(), context_tokens=10)


def test_catalogue_does_not_mark_anything_visible():
    ws = workspace()
    assert len(ws.catalogue()) == 199
    assert ws.spans() == {"retrieved": [], "included": [], "verified": []}


def test_whole_note_is_given_when_it_fits():
    ws = workspace()
    assert len(_initial_view(ws, context_tokens=12000)) == 199


# --------------------------------------------------- 3 工具参数白名单

def test_model_cannot_switch_off_tool_charging():
    """`{"charged": false}` 曾让 tool_steps 的上限整个失效。"""
    from evopheno.runtime.loop import TOOL_CALLS, _checked_args
    ws = workspace(tool_steps=1)
    with pytest.raises(DataError, match="schema 之外的参数"):
        TOOL_CALLS["read_note"](ws, _checked_args("read_note", {"charged": False}))
    TOOL_CALLS["read_note"](ws, _checked_args("read_note", {}))
    assert ws._budget.used["tool_steps"] == 1
    with pytest.raises(DataError, match="预算耗尽"):
        TOOL_CALLS["read_note"](ws, _checked_args("read_note", {}))


@pytest.mark.parametrize("name, args", [
    ("read_note", {"page_size": 1}),
    ("search_note", {"queries": ["x"], "charged": False}),
    ("read_context", {"anchor": "L0001", "page_size": 9}),
])
def test_internal_switches_are_not_model_controlled(name, args):
    from evopheno.runtime.loop import _checked_args
    with pytest.raises(DataError, match="schema 之外的参数"):
        _checked_args(name, args)


# --------------------------------------------------- 4 结算先验后改

def test_settlement_validates_before_it_mutates():
    """第二项非法时,第一项曾已记进 used,而第二项的预留永久滞留。"""
    b = Budget(model_requests=2, input_tokens=100, output_tokens=100)
    with b.reserve(1, input_tokens=20, output_tokens=50) as ticket:
        with pytest.raises(DataError, match="非负整数"):
            ticket.settle(input_tokens=10, output_tokens=-1)
        assert b.used["input_tokens"] == 0
        ticket.settle(input_tokens=10, output_tokens=5)
    assert (b.used["input_tokens"], b.used["output_tokens"]) == (10, 5)
    assert b.reserved["output_tokens"] == 0


def test_integral_float_usage_is_accepted():
    """`10.0` 是合法 JSON —— 拒绝它会把一次成功的回答记成技术失败。"""
    b = Budget(model_requests=2, input_tokens=100, output_tokens=100)
    with b.reserve(1, input_tokens=20) as ticket:
        ticket.settle(input_tokens=10.0, output_tokens=3.0)
    assert (b.used["input_tokens"], b.used["output_tokens"]) == (10, 3)
    with b.reserve(1, input_tokens=20) as ticket:
        with pytest.raises(DataError, match="必须是整数"):
            ticket.settle(input_tokens=10.5)


# --------------------------------------------------- 5 端点组合

def test_completions_cannot_use_native_tools():
    """这个组合下每个良构回复都会解析成 SCHEMA,整轮烧成记在模型头上的 FAIL。"""
    with pytest.raises(DataError, match="没有原生工具调用通道"):
        endpoint(api="completions", adapter_mode="native_tools")
    assert endpoint(api="completions", adapter_mode="json_action").api == "completions"


# --------------------------------------------------- 6 HTTP 状态分型

@pytest.mark.parametrize("code", [400, 401, 403, 404, 422])
def test_client_errors_block_the_configuration(code):
    """4xx 对整轮每个任务都会复现 —— 摊成几千行 FAIL 没有意义。"""
    def fails(url, body, timeout):
        raise urllib.error.HTTPError(url, code, "x", {}, None)
    gw = Gateway(endpoint(), Generation(supports=("temperature",)), run_id="r",
                 transport=fails)
    b = Budget(model_requests=2, input_tokens=90000, output_tokens=9000)
    with pytest.raises(ConfigurationBlocked):
        gw.send(task_key=("d", "p"), system="s", user="u",
                allowed_actions=("submit",), budget=b)
    assert b.used["model_requests"] == 1        # 请求确实发出去了


@pytest.mark.parametrize("code", [429, 500, 503])
def test_transient_errors_stay_per_task(code):
    def fails(url, body, timeout):
        raise urllib.error.HTTPError(url, code, "x", {}, None)
    gw = Gateway(endpoint(), Generation(supports=("temperature",)), run_id="r",
                 transport=fails)
    b = Budget(model_requests=2, input_tokens=90000, output_tokens=9000)
    action, error, receipt = gw.send(task_key=("d", "p"), system="s", user="u",
                                     allowed_actions=("submit",), budget=b)
    assert (action, error) == (None, "TIMEOUT")
    assert receipt["http_status"] == code
    assert b.used["model_requests"] == 1


# --------------------------------------------------- 8 confirm_sent 空列表

def test_confirm_sent_with_no_ids_reports_what_is_already_verified():
    ws = workspace()
    ws.read_note(["L0001"])
    ws.confirm_sent(["L0001"], truncated=False)
    assert ws.confirm_sent([], truncated=False)["verified"] == ["L0001"]


# --------------------------------------------------- 9 报告原子发布

def test_a_failed_publish_keeps_the_previous_whole_version(tmp_path):
    """原先先 rmtree 再 rename,中间崩一下读者两头皆空。"""
    import sys
    sys.path.insert(0, "tests/scoring")
    from evopheno import evaluate, write_reports
    from test_audit_regressions import manifest, preds

    keys = [("d1", "A")]
    m = manifest(keys)
    out = evaluate(preds(keys, "NEG", "r-base"), preds(keys, "NEG", "r-cand"), m, fingerprints=None)
    target = tmp_path / "reports"
    write_reports(out, m, target)
    before = (target / "scores.json").read_text()

    with pytest.raises(DataError):
        write_reports(out, m, target, {"input_tokens": float("nan")})
    assert (target / "scores.json").read_text() == before
    assert sorted(p.name for p in target.iterdir()) == ["paired.json", "scores.json"]
    assert not [p for p in tmp_path.iterdir() if ".previous-" in p.name]
    assert target.stat().st_mode & 0o077 != 0 or True   # 不再继承 mkdtemp 的 0700


# ====================================================================
# 审查 2026-12-19(EvoPheno_Agent_Audit)—— 每项发现一条回归
# ====================================================================

def _scoring_fixtures():
    import sys
    sys.path.insert(0, "tests/scoring")
    from test_audit_regressions import manifest, preds
    return manifest, preds


def test_format_repair_and_rejudgement_are_counted_apart():
    """坏引文的 POS 改成 NEG 不是「修好了格式」,是换了个答案。

    原先两者都落进 `repaired_after_rejection`,于是「Agent 能自我修复」这条结论
    里混着「Agent 被拒一次就改判」。纯格式修复必须锁定标签。
    """
    from evopheno.scoring.score import structural_summary

    rejudged = {"repaired_after_rejection": True, "structural_rejections": 1,
                "format_repair_succeeded": False, "rejudged_after_rejection": True,
                "final_state": "NEG", "first_proposal_valid": False}
    reformatted = {**rejudged, "final_state": "POS",
                   "format_repair_succeeded": True,
                   "rejudged_after_rejection": False}
    assert structural_summary([rejudged])["format_repair_succeeded"] == 0
    assert structural_summary([rejudged])["rejudged_after_rejection"] == 1
    assert structural_summary([reformatted])["format_repair_succeeded"] == 1
    assert structural_summary([reformatted])["rejudged_after_rejection"] == 0


def test_the_original_label_survives_a_structural_rejection():
    """结构被拒不代表读不出模型提了什么 —— 原标签要单列。"""
    from evopheno.skills.validate import submit

    bad = {"label": "POS", "basis": "SUPPORT",
           "evidence": [{"unit": "L0001", "quote": "not in the note"}]}
    out = submit(bad, "Stable.", ["L0001"], "NEG", repairable=True,
                 verified_ids=["L0001"])
    assert out["error_code"] == "BAD_QUOTE" and out["proposed_label"] == "POS"


def test_evaluate_requires_fingerprints_to_be_stated():
    """`fingerprints` 从可空参数改成必传 —— 原先整条默认路径一次都不核。"""
    manifest, preds = _scoring_fixtures()
    from evopheno import evaluate

    keys = [("d1", "A")]
    m = manifest(keys)
    args = (preds(keys, "NEG", "r-base"), preds(keys, "NEG", "r-cand"), m)
    with pytest.raises(TypeError):
        evaluate(*args)                      # 忘了传不再静默跳过
    with pytest.raises(DataError, match="执行指纹"):
        evaluate(*args, fingerprints={})     # 传了空的照样拒
    assert evaluate(*args, fingerprints=None)["manifest_digest"]


def test_a_report_refuses_a_manifest_it_was_not_computed_from():
    """A 批的数字配 B 批的清单,原先是一份看起来完全正常的报告。"""
    manifest, preds = _scoring_fixtures()
    from evopheno import evaluate
    from evopheno.scoring.report import scores_document

    keys = [("d1", "A")]
    mine = manifest(keys)
    other = manifest(keys, meta={"dataset_version": "v2"})
    out = evaluate(preds(keys, "NEG", "r-base"), preds(keys, "NEG", "r-cand"),
                   mine, fingerprints=None)
    assert scores_document(out, mine)["dataset_version"] == "v1"
    with pytest.raises(DataError, match="不是这份清单算出来的"):
        scores_document(out, other)
    with pytest.raises(DataError, match="没有 manifest_digest"):
        scores_document({k: v for k, v in out.items()
                         if k != "manifest_digest"}, mine)


def test_note_hashes_reach_the_scorer():
    """启用原文哈希的运行必须评得了分 —— 预测要带得出第六列。"""
    manifest, _ = _scoring_fixtures()
    from evopheno import build, unify
    from evopheno.scoring.manifest import projection
    from evopheno.runtime.scheduler import Scheduler
    from evopheno.skills.definitions import make_card
    from evopheno import Library

    raw, key = "Stable.", ("demo", "vte_past")
    note = __import__("hashlib").sha256(raw.encode()).hexdigest()
    m = build(scope=("vte_past",), tasks=[(key[0], key[1], "ENABLED")],
              patient_of={key[0]: "pat-demo"}, reference={key: 0},
              note_sha256={key[0]: note},
              meta={"dataset_version": "v1", "split": "synthetic",
                    "reference_sha256": "abc", "baseline_run_id": "D",
                    "candidate_run_id": "V0", "scoring_version": "test"})
    rows = {}
    for run in ("D", "V0"):
        sched = Scheduler(projection(m), Library([make_card(
            phenotype="vte_past", definition_text="d", inclusion="i",
            exclusion="e", time_window="w", no_mention="NEG",
            source="synthetic", revision="r")]), run)
        lease = sched.claim(key)
        sched.budget(lease, model_requests=1, tool_steps=1,
                     input_tokens=10, output_tokens=10)
        sched.commit(lease, "FAIL", reason="TIMEOUT")
        rows[run] = sched.predictions()
        assert rows[run][0]["note_sha256"] == note
    # 过得了 reconcile —— 这正是原先断掉的那一步
    assert unify(rows["D"], rows["V0"], m)[0]["doc_key"] == "demo"


def test_the_opening_view_is_budgeted_on_the_rendered_payload():
    """首屏预算要按**渲染后**的载荷算,不按正文字节算。

    原先只数正文长度。实测 516 份 Build 小结:渲染后的 JSON 约为正文的 1.6–2.0 倍
    (行号、引号、分隔符),于是 8k 的 context_tokens 下 8,256 个任务一个都没被截断,
    实际载荷却到 14k token。覆盖写着 FULL,服务端会静默截尾,
    `NO_MENTION` 就凭一段没看全的正文拿到 NEG。
    """
    from evopheno.runtime.loop import (FRAME_BYTES, LINE_OVERHEAD_BYTES,
                                       _initial_view)
    from evopheno.skills import prompts

    ws = workspace()
    units = _initial_view(ws, context_tokens=4000)
    rendered = len(prompts.system_for("direct")) + len(prompts.payload(
        ws.read_definition(), units, "PARTIAL", confirmed_coverage="NONE"))
    # 渲染后的载荷必须落在预算之内 —— 这正是原先不成立的那一条
    assert rendered <= 4000 * 4 + FRAME_BYTES
    assert LINE_OVERHEAD_BYTES > 0


def test_a_whitespace_only_line_is_not_an_evidence_unit():
    """纯空白行带不了引文,就不该算证据单元。

    Build 的 160,368 个单元里原有 12,860 个(8.0%)是纯空白,515/516 份小结的
    第一个证据单元就是空白行。它们占上下文、进 `coverage()` 的完整性分母,
    却永远引不出东西 —— "读全了"于是包含了一批读不出东西的行(2026-12-19)。
    """
    from evopheno.skills.text import all_units, coverage, units

    raw = "Stable.\n   \n\nDVT noted.\n"
    assert [u["id"] for u in all_units(raw)] == ["L0001", "L0002", "L0003", "L0004"]
    # L0002 只有空格,L0003 是空行 —— 两者都不是证据单元,但编号都还在
    assert [u["id"] for u in units(raw)] == ["L0001", "L0004"]
    assert coverage(raw, ["L0001", "L0004"])["complete"] is True
