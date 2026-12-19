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


def test_registry_digest_matches_the_approved_value():
    """钉死在批准值上 —— 只比两次调用自身等于什么都没查(审查 2026-12-18)。"""
    assert prompts.registry_digest() == prompts.APPROVED_DIGEST
    assert len(prompts.APPROVED_DIGEST) == 16
    prompts.check_registry()


def test_changing_a_template_breaks_the_pin(monkeypatch):
    """**点名是哪个角色变了。** 全局摘要只能说"注册表动过",答不了"谁动过" ——
    加一个 A0 就会让从没改过的 D 跟着变(2026-12-19)。
    """
    monkeypatch.setattr(prompts, "DIRECT_V1", prompts.DIRECT_V1 + " extra")
    monkeypatch.setitem(prompts.ROLES, "direct", prompts.DIRECT_V1)
    with pytest.raises(DataError, match=r"摘要与批准值不符.*direct"):
        prompts.check_registry()


def test_shared_block_requires_whole_line_verbatim_quoting():
    """实测:缺这句时 D 在 40 份真实小结上结构性失败 3 条,V0 全部修好。"""
    assert "Copy the whole line byte for byte" in prompts.SHARED_V1


def test_shared_block_is_prepended_to_every_role():
    for role in prompts.ROLES:
        system = prompts.system_for(role)
        shared = prompts.SHARED_FOR.get(role, prompts.SHARED_V1)
        assert system.startswith(shared)
        assert prompts.ROLES[role] in system
    with pytest.raises(DataError, match="未知角色"):
        prompts.system_for("optimizer")


def test_zeroshot_asks_for_a_label_and_nothing_else():
    """Z 的共享块里**不能有引文要求** —— 那正是 Z 与 D 的分界。

    D 的共享块有九行在讲怎么引用原文。留着它们,Z 就会把"抄错一个空格"也变成
    一次失败,于是 Z 作为基线时,它与 A0 的差里混着格式失败(实验设计 2026-12-19)。
    """
    system = prompts.system_for("zeroshot")
    for citation in ("Cite exact", "Copy the whole line byte for byte",
                     "basis", "evidence", "SUPPORT", "NO_MENTION"):
        assert citation not in system, f"Z 的提示词里不该出现 {citation!r}"
    assert "exactly one field: label" in system
    assert prompts.ALLOWED_ACTIONS["zeroshot"] == ("submit",)


def test_payload_is_one_json_object_of_pure_data():
    body = json.loads(prompts.payload(CARD, UNITS, "FULL"))
    # §审查 2026-12-19:本次请求覆盖与此前已确认覆盖**分开说**
    assert set(body) == {"definition", "lines", "request_coverage",
                         "confirmed_coverage"}
    assert body["request_coverage"] == "FULL"
    assert body["confirmed_coverage"] == "NONE"       # 首轮必然没有确认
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
    with pytest.raises(DataError, match="本次请求覆盖状态非法"):
        prompts.payload(CARD, UNITS, "MAYBE")
    with pytest.raises(DataError, match="已确认覆盖状态非法"):
        prompts.payload(CARD, UNITS, "FULL", confirmed_coverage="MAYBE")


def test_turn_notice_carries_runtime_facts_the_model_cannot_self_report():
    """§06 末段:每轮另给工具名、**参数约束**、剩余额度和实际可见范围。

    原先只列动作名称,JSON 模式下模型没有别处能看到参数(审查 2026-12-19)。
    """
    notice = json.loads(prompts.turn_notice({"model_requests": 3}, ["L0001"],
                                            ("submit", "record_evidence")))
    assert notice["remaining_budget"] == {"model_requests": 3}
    assert notice["visible_units"] == ["L0001"]
    assert set(notice["allowed_actions"]) == {"submit", "record_evidence"}
    assert set(notice["allowed_actions"]["record_evidence"]["args"]) == {
        "unit", "quote", "role", "when", "subject"}
    assert "recorded_evidence" not in notice           # 没登记就不出现


def test_turn_notice_replays_recorded_evidence_every_turn():
    evidence = [{"evidence_id": "E0001", "unit": "L0001", "quote": "x",
                 "role": "support", "when": None, "subject": None}]
    notice = json.loads(prompts.turn_notice({}, ["L0001"], ("submit",),
                                            evidence=evidence))
    assert notice["recorded_evidence"] == evidence


def test_direct_role_may_only_submit():
    assert prompts.ALLOWED_ACTIONS["direct"] == ("submit",)
    assert "submit" not in prompts.ALLOWED_ACTIONS["review"]
    assert "return_review" in prompts.ALLOWED_ACTIONS["review"]
