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
