"""AG1-AG3: the agent loop, skills and B2 arbitration."""

import json
import urllib.error

import pytest

from conftest import FakeEndpoint, user_payload
from evopheno.strategies import agent, zeroshot
from evopheno.task import BudgetExhausted
from test_client import run_task

BIG = {"model_requests": 6, "tool_steps": 5, "input_tokens": 10**6, "output_tokens": 10**6}


def scripted(*replies):
    it = iter(replies)
    return FakeEndpoint(lambda body: next(it))


def test_ag1_direct_submit():
    fake = scripted('{"action": "submit", "args": {"label": 1}}')
    outcome, log, _ = run_task(agent, fake, budget=BIG, skills=("search_note",))
    assert outcome.label == 1 and len(fake.bodies) == 1
    assert sum(e["kind"] == "sent" for e in log) == 1


def test_ag1_tool_then_submit_logs_every_request():
    fake = scripted('{"action": "search_note", "args": {"queries": ["patient"]}}',
                    '{"action": "submit", "args": {"label": 0}}')
    outcome, log, ctx = run_task(agent, fake, budget=BIG, skills=("search_note",))
    assert outcome.label == 0 and len(fake.bodies) == 2
    kinds = [e["kind"] for e in log]
    assert kinds == ["sent", "reply", "tool", "sent", "reply"]
    assert ctx.budget.used["model_requests"] == 2 and ctx.budget.used["tool_steps"] == 1
    obs = json.loads(fake.bodies[1]["messages"][-1]["content"])["observation"]
    assert obs["matched_lines"] >= 1


def test_ag1_bad_format_costs_a_turn_and_budget_ends_in_fail():
    fake = scripted('{"label": 1}', "nope", '{"action":"submit","args":{"label":"1"}}')
    with pytest.raises(BudgetExhausted):
        run_task(agent, fake, budget={**BIG, "model_requests": 3})
    assert len(fake.bodies) == 3


def test_unavailable_tool_is_refused():
    fake = scripted('{"action": "verify_criteria", "args": {}}',
                    '{"action": "submit", "args": {"label": 0}}')
    outcome, log, ctx = run_task(agent, fake, budget=BIG, skills=("search_note",))
    tool = [e for e in log if e["kind"] == "tool"][0]
    assert "not available" in tool["observation"]["error"]
    assert ctx.budget.used["tool_steps"] == 0


def test_exhausted_tool_budget_lets_the_agent_still_submit():
    search = '{"action": "search_note", "args": {"queries": ["patient"]}}'
    fake = scripted(search, search, search, '{"action": "submit", "args": {"label": 1}}')
    outcome, log, ctx = run_task(agent, fake, budget={**BIG, "tool_steps": 2},
                                 skills=("search_note",))
    assert outcome.label == 1
    assert ctx.budget.used["tool_steps"] == 2
    tools = [e for e in log if e["kind"] == "tool"]
    assert len(tools) == 3 and "exhausted" in tools[-1]["observation"]["error"]


def test_ag2_same_parent_is_identical_and_one_change_is_visible():
    def go():
        fake = scripted('{"action": "search_note", "args": {"queries": ["plan"]}}',
                        '{"action": "submit", "args": {"label": 0}}')
        outcome, _, _ = run_task(agent, fake, budget=BIG, skills=("search_note",))
        return outcome, fake.bodies
    a, b = go(), go()
    assert a[0] == b[0] and a[1] == b[1]

    from evopheno import prompts
    before = prompts.system("agent")
    after = prompts.system("agent", "Check medication lists before submitting.")
    assert after.startswith(before) and after != before


def test_ag3_tools_never_turn_a_miss_into_a_label():
    fake = scripted('{"action": "discover_evidence", "args": {"concepts": ["LVEF"]}}',
                    '{"action": "submit", "args": {"label": 1}}')
    outcome, log, _ = run_task(agent, fake, budget=BIG, skills=("discover_evidence",))
    obs = [e for e in log if e["kind"] == "tool"][0]["observation"]
    assert obs["matched_lines"] == 0 and "label" not in obs
    assert outcome.label == 1                      # the model still decides the label


# ------------------------------------------------------------ B2 arbitration

from conftest import config                                          # noqa: E402
from evopheno import DataError                                       # noqa: E402
from evopheno.strategies import arbitrate                            # noqa: E402

KEY = ("d1", "hfref")


def arb(primary, reviewer, *replies, seed=7):
    fake = scripted(*replies) if replies else FakeEndpoint()
    strategy = arbitrate({"primary": {KEY: primary}, "reviewer": {KEY: reviewer}}, seed)
    outcome, log, _ = run_task(strategy, fake)
    return outcome, fake


def test_b2_agreement_sends_nothing():
    outcome, fake = arb("1", "1")
    assert outcome.label == 1 and outcome.detail["path"] == "agree" and fake.bodies == []


def test_b2_disagreement_sends_one_anonymous_request():
    outcome, fake = arb("1", "0", '{"label": 0}')
    assert outcome.label == 0 and len(fake.bodies) == 1
    assert outcome.detail["path"] == "adjudicate" and outcome.detail["informed"] is True
    payload = user_payload(fake.bodies[0])
    assert sorted(r["label"] for r in payload["readers"]) == [0, 1]
    assert [r["reader"] for r in payload["readers"]] == ["A", "B"]
    text = json.dumps(fake.bodies[0])
    for leak in ("primary", "reviewer", "gemma", "oss", "B1"):
        assert leak not in text


def test_b2_order_is_deterministic_and_varies_by_seed():
    orders = {arb("1", "0", '{"label": 1}', seed=s)[0].detail["order"][0] for s in range(16)}
    assert orders == {"primary", "reviewer"}
    once = arb("1", "0", '{"label": 1}', seed=3)[0].detail["order"]
    assert arb("1", "0", '{"label": 1}', seed=3)[0].detail["order"] == once


@pytest.mark.parametrize("primary,reviewer,reason", [
    ("FAIL", "1", "PRIMARY_FAILED"), ("1", "FAIL", "REVIEW_FAILED")])
def test_b2_a_failed_opinion_is_a_failure_not_a_fallback(primary, reviewer, reason):
    outcome, fake = arb(primary, reviewer)
    assert outcome.label is None and outcome.reason == reason and fake.bodies == []


def test_b2_unparseable_arbitration_fails():
    outcome, _ = arb("1", "0", "yes")
    assert outcome.label is None and outcome.reason == "ADJUDICATION_FAILED"


@pytest.mark.parametrize("over,needle", [
    ({}, "opinions"),
    ({"opinions": {"primary": "a"}}, "opinions"),
    ({"opinions": {"primary": "a", "reviewer": "b"}, "skills": ["search_note"]}, "no tools"),
    ({"opinions": {"primary": "a", "reviewer": "b"},
      "budget": {"model_requests": 2}}, "model_requests"),
])
def test_b2_config_validation(over, needle):
    with pytest.raises(DataError, match=needle):
        config(strategy="arbitrate", **over)


def test_opinions_only_for_arbitrate():
    with pytest.raises(DataError, match="arbitrate"):
        config(opinions={"primary": "a", "reviewer": "b"})


def test_a_model_error_mid_loop_fails_the_task():
    def reply(body):
        if len(body["messages"]) == 2:
            return '{"action": "search_note", "args": {"queries": ["patient"]}}'
        return urllib.error.HTTPError("http://localhost/svc", 504, "gateway", {}, None)
    outcome, log, _ = run_task(agent, FakeEndpoint(reply), budget=BIG, skills=("search_note",))
    assert outcome.label is None and outcome.reason == "SERVER_ERROR"


def test_a_bad_tool_call_is_an_observation_and_costs_a_step():
    fake = scripted('{"action": "search_note", "args": {"queries": []}}',
                    '{"action": "submit", "args": {"label": 0}}')
    outcome, log, ctx = run_task(agent, fake, budget=BIG, skills=("search_note",))
    tool = [e for e in log if e["kind"] == "tool"][0]
    assert "non-empty" in tool["observation"]["error"]
    assert outcome.label == 0 and ctx.budget.used["tool_steps"] == 1
