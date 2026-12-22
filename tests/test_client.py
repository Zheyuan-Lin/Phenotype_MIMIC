"""Endpoint client: context limit, single send, route, identity and error mapping."""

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


def test_context_boundary():
    # measure the real first-turn count, then set the limit exactly at it and one below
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
    assert fake.bodies == []                      # nothing is sent if it does not fit


def test_truncated_reply_is_not_a_negative():
    outcome, _, _ = run_task(zeroshot, FakeEndpoint(finish="length"))
    assert outcome.final_state == "FAIL" and outcome.reason == "TRUNCATED"


def test_zeroshot_sends_once_and_reports_errors_as_given():
    fake = FakeEndpoint(lambda body: '{"label": 1}')
    outcome, log, _ = run_task(zeroshot, fake)
    assert outcome.label == 1 and len(fake.bodies) == 1

    # an invalid first answer is neither repaired nor resent
    fake = FakeEndpoint(lambda body: "I think yes")
    outcome, _, _ = run_task(zeroshot, fake)
    assert outcome.reason == "PARSE" and len(fake.bodies) == 1

    fake = FakeEndpoint(lambda body: urllib.error.URLError("timeout"))
    outcome, log, _ = run_task(zeroshot, fake)
    assert outcome.reason == "TIMEOUT" and len(fake.bodies) == 1
    assert [e["kind"] for e in log] == ["sent", "reply"]
    assert "tools" not in fake.bodies[0]


def test_route_identity_and_usage():
    with pytest.raises(ConfigBlocked, match="allowlist"):
        Endpoint(alias="oss120", model="m", base_url="http://evil.example/svc",
                 allowed_hosts=("localhost",), context_tokens=1000)
    with pytest.raises(ConfigBlocked, match="answered as"):
        run_task(zeroshot, FakeEndpoint(lambda body: {
            "model": "other", "usage": {}, "choices": [
                {"message": {"content": '{"label": 0}'}, "finish_reason": "stop"}]}))
    with pytest.raises(ConfigBlocked, match="answered as"):
        run_task(zeroshot, FakeEndpoint(lambda body: {     # a reply without identity is refused
            "choices": [{"message": {"content": '{"label": 0}'}, "finish_reason": "stop"}]}))
    redirect = urllib.error.HTTPError("http://localhost/svc", 307, "redirect", {}, None)
    with pytest.raises(ConfigBlocked, match="redirect"):
        run_task(zeroshot, FakeEndpoint(lambda body: redirect))
    unauthorized = urllib.error.HTTPError("http://localhost/svc", 401, "no", {}, None)
    with pytest.raises(ConfigBlocked):
        run_task(zeroshot, FakeEndpoint(lambda body: unauthorized))

    outcome, log, ctx = run_task(zeroshot, FakeEndpoint(usage=False))
    assert outcome.label == 0
    assert ctx.budget.usage_missing == 1
    reply = [e for e in log if e["kind"] == "reply"][0]
    assert reply["input_tokens"] is None and reply["output_tokens"] is None


def test_server_error_is_reported_apart_from_timeout():
    gateway = urllib.error.HTTPError("http://localhost/svc", 504, "gateway", {}, None)
    outcome, _, _ = run_task(zeroshot, FakeEndpoint(lambda body: gateway))
    assert outcome.label is None and outcome.reason == "SERVER_ERROR"


def test_unknown_context_blocks_client():
    endpoint = Endpoint(alias="oss120", model="m", base_url="http://localhost/svc",
                        allowed_hosts=("localhost",))
    from evopheno.client import Client
    with pytest.raises(ConfigBlocked, match="context"):
        Client(endpoint)


def test_context_exceeded_after_first_turn_is_task_local():
    """Overflow after the first turn fails the task, not the configuration."""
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


def test_environment_proxies_are_never_used(monkeypatch):
    import urllib.request
    from evopheno import client as client_module
    monkeypatch.setenv("http_proxy", "http://proxy.example:3128")
    assert not [h for h in client_module._OPENER.handlers
                if isinstance(h, urllib.request.ProxyHandler) and h.proxies]


@pytest.mark.parametrize("raised,reason", [
    (json.JSONDecodeError("not json", "<html>", 0), "MALFORMED"),
    (urllib.error.HTTPError("http://localhost/svc", 400, "bad", {}, None), "BAD_REQUEST"),
])
def test_one_bad_reply_fails_only_its_task(raised, reason):
    outcome, log, _ = run_task(zeroshot, FakeEndpoint(lambda body: raised))
    assert outcome.label is None and outcome.reason == reason
    assert [e["kind"] for e in log] == ["sent", "reply"]


def test_count_failure_is_not_logged_as_sent():
    from evopheno.client import CountFailed

    async def broken(endpoint, body):
        raise CountFailed("token count failed: HTTP 502")
    fake = FakeEndpoint()
    outcome, log, ctx = run_task(zeroshot, fake, count=broken)
    assert outcome.reason == "COUNT_FAILED" and fake.bodies == []
    assert [e["kind"] for e in log] == ["not_sent"]          # never "sent"
    assert ctx.budget.used["model_requests"] == 0


def test_llamacpp_token_count_maps_failures(monkeypatch):
    from evopheno import client as client_module
    from evopheno.client import CountFailed, llamacpp_token_count
    endpoint = Endpoint(alias="gemma31", model="m", base_url="http://localhost/svc",
                        allowed_hosts=("localhost",), context_tokens=1000)
    body = {"messages": [{"role": "user", "content": "x"}]}

    def serve(answers):
        it = iter(answers)

        def post(url, payload, timeout):
            out = next(it)
            if isinstance(out, BaseException):
                raise out
            return out
        monkeypatch.setattr(client_module, "_post", post)

    serve([{"prompt": "rendered"}, {"tokens": [1, 2, 3]}])
    assert asyncio.run(llamacpp_token_count(endpoint, body)) == 3
    for failure in (urllib.error.HTTPError("u", 502, "gateway", {}, None),
                    urllib.error.URLError("timeout"), ValueError("not json")):
        serve([failure])
        with pytest.raises(CountFailed):
            asyncio.run(llamacpp_token_count(endpoint, body))
    serve([{"prompt": "rendered"}, {"no": "tokens"}])
    with pytest.raises(CountFailed):
        asyncio.run(llamacpp_token_count(endpoint, body))
    serve([urllib.error.HTTPError("u", 404, "missing", {}, None)])
    with pytest.raises(ConfigBlocked):
        asyncio.run(llamacpp_token_count(endpoint, body))


def test_endpoint_from_env(monkeypatch):
    from evopheno.client import endpoint_from_env
    monkeypatch.setenv("EVO_ALLOWED_HOSTS", "localhost")
    monkeypatch.delenv("EVO_GEMMA31_MODEL", raising=False)
    with pytest.raises(ConfigBlocked, match="not set"):
        endpoint_from_env("gemma31")
    monkeypatch.setenv("EVO_GEMMA31_MODEL", "m")
    monkeypatch.setenv("EVO_GEMMA31_ROUTE", "http://localhost/gemma4")
    monkeypatch.setenv("EVO_GEMMA31_CONTEXT", "CHANGE-ME")
    with pytest.raises(ConfigBlocked, match="integer"):
        endpoint_from_env("gemma31")
    monkeypatch.setenv("EVO_GEMMA31_CONTEXT", "32768")
    endpoint = endpoint_from_env("gemma31")
    assert endpoint.context_tokens == 32768
    assert endpoint.url == "http://localhost/gemma4/v1/chat/completions"
