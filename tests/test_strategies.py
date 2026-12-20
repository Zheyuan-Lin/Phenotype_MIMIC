"""AG1–AG3:默认 Agent、技能、独立复核。"""

import json

import pytest

from conftest import FakeEndpoint, user_payload
from evopheno.config import Review
from evopheno.strategies import agent, with_review, zeroshot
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


@pytest.mark.parametrize("initial,review,adjudication,rule,want,path", [
    ("1", "1", None, "reviewer", 1, "agree"),
    ("1", "0", None, "reviewer", 0, "reviewer"),          # 分歧改对或改错由评分决定
    ("1", "0", "1", "adjudicate", 1, "adjudicate"),
])
def test_ag1_review_paths(initial, review, adjudication, rule, want, path):
    def reply(body):
        system = body["messages"][0]["content"]
        if "independent reviewer" in system:
            assert "labels" not in user_payload(body)          # 看不到初判
            return f'{{"label": {review}}}'
        if "disagreed" in system:
            assert user_payload(body)["labels"] == [int(initial), int(review)]
            return f'{{"label": {adjudication}}}'
        return f'{{"label": {initial}}}'
    roles = ("main", "reviewer", "adjudicator")
    outcome, log, _ = run_task(with_review(zeroshot, Review(on_disagree=rule)),
                               FakeEndpoint(reply), budget={**BIG, "model_requests": 3},
                               roles=roles)
    assert outcome.label == want and outcome.detail["path"] == path
    steps = [e["step"] for e in log if e["kind"] == "sent"]
    assert steps == ["Z", "review"] + (["adjudicate"] if rule == "adjudicate" else [])


def test_review_failure_is_a_failure_not_a_fallback():
    def reply(body):
        if "independent reviewer" in body["messages"][0]["content"]:
            return "unsure"
        return '{"label": 1}'
    outcome, _, _ = run_task(with_review(zeroshot, Review()), FakeEndpoint(reply),
                             budget={**BIG, "model_requests": 2}, roles=("main", "reviewer"))
    assert outcome.final_state == "FAIL" and outcome.reason == "REVIEW_FAILED"
    assert outcome.detail["initial"] == 1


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
    assert outcome.label == 1                      # 最终标签由模型独立决定


# ------------------------------------------------------------ B2 · 缓存意见仲裁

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
    ({"opinions": {"primary": "a", "reviewer": "b"}, "skills": ["search_note"]}, "工具"),
    ({"opinions": {"primary": "a", "reviewer": "b"},
      "budget": {"model_requests": 2}}, "model_requests"),
])
def test_b2_config_validation(over, needle):
    with pytest.raises(DataError, match=needle):
        config(strategy="arbitrate", **over)


def test_opinions_only_for_arbitrate_and_absent_from_other_digests():
    with pytest.raises(DataError, match="arbitrate"):
        config(opinions={"primary": "a", "reviewer": "b"})
    assert "opinions" not in config().record()
