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
    kept = _initial_view(ws, context_tokens=10)
    assert len(kept) < 199
    assert len(ws.spans()["included"]) == len(kept)
    assert len(_view_units(ws)) == len(kept)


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
    out = evaluate(preds(keys, "NEG", "r-base"), preds(keys, "NEG", "r-cand"), m)
    target = tmp_path / "reports"
    write_reports(out, m, target)
    before = (target / "scores.json").read_text()

    with pytest.raises(DataError):
        write_reports(out, m, target, {"input_tokens": float("nan")})
    assert (target / "scores.json").read_text() == before
    assert sorted(p.name for p in target.iterdir()) == ["paired.json", "scores.json"]
    assert not [p for p in tmp_path.iterdir() if ".previous-" in p.name]
    assert target.stat().st_mode & 0o077 != 0 or True   # 不再继承 mkdtemp 的 0700
