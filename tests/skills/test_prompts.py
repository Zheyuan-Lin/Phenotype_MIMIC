"""提示词注册表 —— 规范 v1.1 §06。

模板逐字取自合同,改一个字就换了模板,所以摘要必须稳定;任务载荷是**纯数据**,
不得夹带患者键、参考、分区或预算。
"""

import json

import pytest

from evopheno import DataError
from evopheno.skills import prompts

CARD = {"phenotype": "vte_past", "definition_text": "Identify a prior DVT.",
        "inclusion": "documented prior event", "exclusion": "active alone",
        "time_window": "before this admission", "no_mention": "NEG",
        "source": "synthetic", "revision": "1", "sha256": "0" * 64}
UNITS = [{"id": "L0001", "text": "History of DVT."},
         {"id": "L0003", "text": "No acute DVT."}]


def test_registry_digest_is_stable():
    assert prompts.registry_digest() == prompts.registry_digest()
    assert len(prompts.registry_digest()) == 16


def test_shared_block_is_prepended_to_every_role():
    for role in prompts.ROLES:
        system = prompts.system_for(role)
        assert system.startswith(prompts.SHARED_V1)
        assert prompts.ROLES[role] in system
    with pytest.raises(DataError, match="未知角色"):
        prompts.system_for("optimizer")


def test_payload_is_one_json_object_of_pure_data():
    body = json.loads(prompts.payload(CARD, UNITS, "FULL"))
    assert set(body) == {"definition", "lines", "verified_coverage"}
    assert set(body["definition"]) == {"phenotype", "definition_text", "inclusion",
                                       "exclusion", "time_window", "no_mention"}
    assert body["lines"] == [{"unit": "L0001", "text": "History of DVT."},
                             {"unit": "L0003", "text": "No acute DVT."}]
    # 来源与版本是审计字段,不进载荷
    assert "source" not in body["definition"] and "sha256" not in body["definition"]


@pytest.mark.parametrize("key", sorted(prompts.FORBIDDEN_PAYLOAD_KEYS))
def test_payload_refuses_every_forbidden_key(key):
    with pytest.raises(DataError, match="载荷含禁止字段"):
        prompts.payload(CARD, UNITS, "FULL", extra={key: "x"})


def test_coverage_word_is_checked():
    with pytest.raises(DataError, match="覆盖状态非法"):
        prompts.payload(CARD, UNITS, "MAYBE")


def test_turn_notice_carries_runtime_facts_the_model_cannot_self_report():
    notice = json.loads(prompts.turn_notice({"model_requests": 3}, ["L0001"],
                                            ("submit",)))
    assert notice == {"remaining_budget": {"model_requests": 3},
                      "visible_units": ["L0001"],
                      "allowed_actions": ["submit"]}


def test_direct_role_may_only_submit():
    assert prompts.ALLOWED_ACTIONS["direct"] == ("submit",)
    assert "submit" not in prompts.ALLOWED_ACTIONS["review"]
    assert "return_review" in prompts.ALLOWED_ACTIONS["review"]
