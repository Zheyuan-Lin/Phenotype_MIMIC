"""I1、I3、I4:上下文、单次发送、路由与身份。"""

import asyncio
import json
import urllib.error

import pytest

from conftest import FakeEndpoint, card, client, note_for
from evopheno.client import ContextExceeded, Endpoint
from evopheno.core import ConfigBlocked
from evopheno.strategies import zeroshot
from evopheno.task import Budget, Context, TaskInput


def run_task(strategy, fake, *, budget=None, skills=(), roles=("main",), **client_kw):
    task = TaskInput("d1", "hfref", card("hfref"), note_for("d1"))
    c = client(fake, **client_kw)
    log = []
    ctx = Context(task, {r: c for r in roles}, Budget(budget or {
        "model_requests": 1, "tool_steps": 0, "input_tokens": 10**6, "output_tokens": 10**6}),
        log.append, skills=skills, decoding={"temperature": 0.0, "max_tokens": 64})
    outcome = asyncio.run(strategy(task, ctx))
    return outcome, log, ctx


def test_i1_context_boundary():
    # 先量出实际首轮输入的计数,再把上限设在“恰好等于”与“超一 token”
    sizes = []

    async def count(endpoint, body):
        n = len(json.dumps(body, ensure_ascii=False)) // 4
        sizes.append(n)
        return n
    run_task(zeroshot, FakeEndpoint(), count=count)
    exact = sizes[-1] + 64

    outcome, _, _ = run_task(zeroshot, FakeEndpoint(), context=exact)
    assert outcome.label == 0
    fake = FakeEndpoint()
    with pytest.raises(ContextExceeded):
        run_task(zeroshot, fake, context=exact - 1)
    assert fake.bodies == []                      # 放不下就不发


def test_i1_truncated_reply_is_not_a_negative():
    outcome, _, _ = run_task(zeroshot, FakeEndpoint(finish="length"))
    assert outcome.final_state == "FAIL" and outcome.reason == "TRUNCATED"


def test_i3_zeroshot_sends_once_and_reports_errors_as_given():
    fake = FakeEndpoint(lambda body: '{"label": 1}')
    outcome, log, _ = run_task(zeroshot, fake)
    assert outcome.label == 1 and len(fake.bodies) == 1

    # 首答不合法:不修复、不重发
    fake = FakeEndpoint(lambda body: "I think yes")
    outcome, _, _ = run_task(zeroshot, fake)
    assert outcome.reason == "PARSE" and len(fake.bodies) == 1

    fake = FakeEndpoint(lambda body: urllib.error.URLError("timeout"))
    outcome, log, _ = run_task(zeroshot, fake)
    assert outcome.reason == "TIMEOUT" and len(fake.bodies) == 1
    assert [e["kind"] for e in log] == ["sent", "reply"]
    assert "tools" not in fake.bodies[0]


def test_i4_route_identity_and_usage():
    with pytest.raises(ConfigBlocked, match="白名单"):
        Endpoint(alias="oss120", model="m", base_url="http://evil.example/svc", api="chat",
                 allowed_hosts=("localhost",), context_tokens=1000)
    with pytest.raises(ConfigBlocked, match="模型"):
        run_task(zeroshot, FakeEndpoint(lambda body: {
            "model": "other", "usage": {}, "choices": [
                {"message": {"content": '{"label": 0}'}, "finish_reason": "stop"}]}))
    with pytest.raises(ConfigBlocked, match="模型"):
        run_task(zeroshot, FakeEndpoint(lambda body: {     # 回包不报身份也不放行
            "choices": [{"message": {"content": '{"label": 0}'}, "finish_reason": "stop"}]}))
    redirect = urllib.error.HTTPError("http://localhost/svc", 307, "redirect", {}, None)
    with pytest.raises(ConfigBlocked, match="重定向"):
        run_task(zeroshot, FakeEndpoint(lambda body: redirect))
    unauthorized = urllib.error.HTTPError("http://localhost/svc", 401, "no", {}, None)
    with pytest.raises(ConfigBlocked):
        run_task(zeroshot, FakeEndpoint(lambda body: unauthorized))

    outcome, log, ctx = run_task(zeroshot, FakeEndpoint(usage=False))
    assert outcome.label == 0
    assert ctx.budget.usage_missing == 1
    reply = [e for e in log if e["kind"] == "reply"][0]
    assert reply["input_tokens"] is None and reply["output_tokens"] is None


def test_unknown_context_blocks_client():
    endpoint = Endpoint(alias="oss120", model="m", base_url="http://localhost/svc",
                        api="chat", allowed_hosts=("localhost",))
    from evopheno.client import Client
    with pytest.raises(ConfigBlocked, match="上下文"):
        Client(endpoint)


def test_context_exceeded_after_first_turn_is_task_local():
    """首轮之后才超限 → 任务记 FAIL(CONTEXT),不阻断配置。"""
    from evopheno.strategies import agent
    replies = iter(['{"action": "search_note", "args": {"queries": ["patient"]}}'] * 5)
    calls = []

    async def count(endpoint, body):
        calls.append(1)
        return 10 if len(calls) == 1 else 10**9
    with pytest.raises(ContextExceeded):
        run_task(agent, FakeEndpoint(lambda body: next(replies)), count=count,
                 skills=("search_note",),
                 budget={"model_requests": 5, "tool_steps": 5,
                         "input_tokens": 10**6, "output_tokens": 10**6})
