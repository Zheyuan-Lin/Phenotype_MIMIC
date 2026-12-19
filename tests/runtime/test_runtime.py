"""运行时验收:定义库、工作区、调度器与生命周期 —— 规范 §1.1、§1.2、§2.1。

全程**不调用任何模型**:提案由测试直接给出,等同夹具里的 `mock_output`。
"""

import pytest

from evopheno.scoring.manifest import projection
from evopheno import (Budget, DataError, Library, Scheduler, Workspace, build,
                      disabled_tasks, expected_tasks, make_card)

RAW = "History of DVT.\r\n\r\nNo acute DVT."
META = {"dataset_version": "v1", "split": "build", "reference_sha256": "ref",
        "baseline_run_id": "r-base", "candidate_run_id": "r-cand",
        "scoring_version": "test"}
CARD = dict(phenotype="vte_past", definition_text="既往 DVT/PE",
            inclusion="原文记载既往事件", exclusion="仅本次住院的活动事件",
            time_window="本次住院之前", no_mention="NEG",
            source="MIPA 补充表 S1", revision="2026-12-17")


def library():
    return Library([make_card(**CARD)])


def manifest(keys=(("d1", "vte_past"),), **over):
    args = {"scope": ("vte_past",),
            "tasks": [(d, p, "ENABLED") for d, p in keys],
            "patient_of": {d: f"pat-{d}" for d, _ in keys},
            "reference": {k: 1 for k in keys}}
    args.update({k: v for k, v in over.items() if k != "meta"})
    return build(meta={**META, **over.get("meta", {})}, **args)


def budget():
    return Budget(model_requests=8, tool_steps=8, child_depth=2)


# ------------------------------------------------------------------ 定义库

def test_card_hash_is_derived_and_checked():
    card = make_card(**CARD)
    assert len(card["sha256"]) == 64
    with pytest.raises(DataError, match="哈希不符"):
        make_card(**{**CARD, "sha256": "0" * 64})


@pytest.mark.parametrize("bad, match", [
    ({"phenotype": "none"}, "不在 16 项之内"),
    ({"no_mention": "MAYBE"}, "未提及规则非法"),
    ({"definition_text": "  "}, "不能为空"),
])
def test_card_fields_are_validated(bad, match):
    with pytest.raises(DataError, match=match):
        make_card(**{**CARD, **bad})


def test_card_missing_and_unknown_fields_rejected():
    with pytest.raises(DataError, match="缺字段"):
        make_card(phenotype="vte_past")
    with pytest.raises(DataError, match="未知字段"):
        make_card(**CARD, hint="先找药")


def test_library_is_read_only():
    lib = library()
    card = lib.read("vte_past")
    card["definition_text"] = "改了"
    assert lib.read("vte_past")["definition_text"] == CARD["definition_text"]
    assert not [a for a in dir(lib) if a in ("write", "update", "add", "set")]
    with pytest.raises(DataError, match="定义库里没有"):
        lib.read("hypertension")
    with pytest.raises(DataError, match="缺这些表型的卡"):
        lib.covers(("vte_past", "depression"))


# ------------------------------------------------------------------ 工作区

def test_workspace_holds_one_note_and_one_phenotype():
    ws = Workspace("d1", RAW, library().read("vte_past"), budget())
    assert ws.doc_key == "d1" and ws.phenotype == "vte_past"
    assert ws.read_definition(audit=True)["revision"] == CARD["revision"]
    # 给模型的定义只有六个字段 —— source/revision/sha256 是审计字段
    assert set(ws.read_definition()) == set(Workspace.MODEL_VISIBLE_CARD)
    assert [u["id"] for u in ws.read_note()["units"]] == ["L0001", "L0003"]
    assert ws.search_note("dvt")["total"] == 2


def test_workspace_rejects_a_mismatched_note_version():
    with pytest.raises(DataError, match="原文哈希与清单不符"):
        Workspace("d1", RAW, library().read("vte_past"), budget(),
                  note_sha256="0" * 64)


def test_workspace_is_destroyed_per_task():
    ws = Workspace("d1", RAW, library().read("vte_past"), budget())
    ws.read_note()
    ws.confirm_sent(["L0001", "L0003"], truncated=False)
    trace = ws.close()
    assert trace["coverage"]["complete"] is True
    assert trace["spans"]["included"] == ["L0001", "L0003"]
    for call in (ws.read_definition, ws.read_note, lambda: ws.search_note("dvt")):
        with pytest.raises(DataError, match="已销毁"):
            call()


ABSENCE = {"label": "NEG", "basis": "NO_MENTION", "evidence": []}


def test_three_span_kinds_are_tracked_separately():
    """§03.3:retrieved 搜到、included 展示过、verified 确认已发且未截断。"""
    with Workspace("d1", RAW, library().read("vte_past"), budget()) as ws:
        ws.search_note("dvt")
        assert ws.spans() == {"retrieved": ["L0001", "L0003"],
                              "included": [], "verified": []}
        ws.read_note()
        assert ws.spans()["included"] == ["L0001", "L0003"]
        assert ws.spans()["verified"] == []


def test_searching_and_reading_are_both_short_of_verified():
    """搜索不是阅读,展示也不是「确认发给模型且未截断」—— 三道门依次过。"""
    with Workspace("d1", RAW, library().read("vte_past"), budget()) as ws:
        ws.search_note("dvt")
        assert ws.submit(ABSENCE)["error_code"] == "PARTIAL_ABSENCE"
        ws.read_note()
        assert ws.submit(ABSENCE)["error_code"] == "PARTIAL_ABSENCE"
        # 截断状态未知时不得计 verified
        ws.confirm_sent(["L0001", "L0003"], truncated=None)
        assert ws.submit(ABSENCE)["error_code"] == "PARTIAL_ABSENCE"
        ws.confirm_sent(["L0001", "L0003"], truncated=False)
        assert ws.coverage()["complete"] is True
        assert ws.submit(ABSENCE)["outcome"] == "NEG"


def test_review_branch_is_read_only_and_one_level_deep():
    """§03.2、§05.3:子分支只读 S1–S4,无提交权,默认一层。"""
    with Workspace("d1", RAW, library().read("vte_past"), budget()) as ws:
        ws.read_note()
        ws.record_evidence("L0001", "History of DVT.", "support")
        branch = ws.review("Is the DVT historical?", ["E0001"])
        assert branch.depth == 1
        assert branch.read_definition()["phenotype"] == "vte_past"
        for forbidden in ("submit", "review", "accept_review"):
            with pytest.raises(DataError, match="子任务无提交权"):
                getattr(branch, forbidden)
        opinion = branch.return_review("SUPPORT",
                                       [{"unit": "L0001",
                                         "quote": "History of DVT."}])
        assert opinion["finding"] == "SUPPORT"
        record = ws.accept_review(opinion["finding"], opinion["evidence"])
        assert record["evidence_ids"] == ["E0002"]
        with pytest.raises(DataError, match="已返回"):
            branch.return_review("SUPPORT")


def test_evidence_keeps_both_sides_and_does_not_adjudicate():
    """S5:同一事件的支持与反证都保留,工具不自动裁决。"""
    with Workspace("d1", RAW, library().read("vte_past"), budget()) as ws:
        ws.read_note()
        support = ws.record_evidence("L0001", "History of DVT.", "support")
        against = ws.record_evidence("L0003", "No acute DVT.", "exclude")
        assert support["role"] != against["role"]
        assert len(ws.close()["evidence"]) == 2


@pytest.mark.parametrize("call, match", [
    (lambda ws: ws.read_note(["L0002"]), "单元不存在"),
    (lambda ws: ws.record_evidence("L0009", "x", "support"), "证据单元不存在"),
    (lambda ws: ws.record_evidence("L0001", "history of dvt.", "support"),
     "逐字匹配"),
    (lambda ws: ws.record_evidence("L0003", "No acute DVT.", "support"),
     "尚未展示过"),
])
def test_workspace_boundaries_raise(call, match):
    with Workspace("d1", RAW, library().read("vte_past"), budget()) as ws:
        ws.read_note(["L0001"])        # 只展示第一单元,第三单元仍在视野外
        with pytest.raises(DataError, match=match):
            call(ws)


def test_budget_is_shared_and_runs_out_loudly():
    tight = Budget(model_requests=1, tool_steps=1, child_depth=0)
    with Workspace("d1", RAW, library().read("vte_past"), tight) as ws:
        ws.read_note()
        with pytest.raises(DataError, match="预算耗尽"):
            ws.search_note("dvt")
    assert tight.remaining()["tool_steps"] == 0


# -------------------------------------------------------------- 调度与生命周期

def test_expected_tasks_come_from_the_manifest_not_from_responses():
    m = manifest([("d1", "vte_past"), ("d2", "vte_past")],
                 tasks=[("d1", "vte_past", "ENABLED"),
                        ("d2", "vte_past", "ENABLED"),
                        ("d3", "vte_past", "DISABLED")],
                 patient_of={d: f"pat-{d}" for d in ("d1", "d2", "d3")},
                 reference={("d1", "vte_past"): 1, ("d2", "vte_past"): 0,
                            ("d3", "vte_past"): 0})
    assert [t["doc_key"] for t in expected_tasks(m)] == ["d1", "d2"]
    assert [t["doc_key"] for t in disabled_tasks(m)] == ["d3"]
    assert all(t["task_state"] == "DISABLED" for t in disabled_tasks(m))


def test_lifecycle_runs_pending_to_terminal():
    m = manifest()
    s = Scheduler(projection(m), library(), "r-base")
    key = ("d1", "vte_past")
    assert s.state[key] == "PENDING"
    s.claim(key)
    assert s.state[key] == "RUNNING"
    with s.workspace(key, RAW, budget()) as ws:
        ws.read_note()
        ws.confirm_sent(["L0001", "L0003"], truncated=False)
        result = ws.submit({"label": "POS", "basis": "SUPPORT",
                            "evidence": [{"unit": "L0001",
                                          "quote": "History of DVT."}]})
    assert s.commit(key, result["outcome"]) == "POS"
    assert s.outstanding() == []
    assert s.predictions() == [{"run_id": "r-base", "split": "build",
                                "doc_key": "d1", "phenotype": "vte_past",
                                "final_state": "POS"}]


def _validated(s, key, label="NEG"):
    """走一遍工作区并通过校验,这样 commit 才有回执可认。"""
    lease = s.claim(key)
    with s.workspace(lease, RAW, budget()) as ws:
        ws.read_note()
        ws.confirm_sent(["L0001", "L0003"], truncated=False)
        proposal = ({"label": "POS", "basis": "SUPPORT",
                     "evidence": [{"unit": "L0001", "quote": "History of DVT."}]}
                    if label == "POS" else
                    {"label": "NEG", "basis": "EXCLUDE",
                     "evidence": [{"unit": "L0003", "quote": "No acute DVT."}]})
        ws.submit(proposal)
    return lease


def test_commit_is_idempotent_and_conflicts_hard_fail():
    s = Scheduler(projection(manifest()), library(), "r-base")
    key = ("d1", "vte_past")
    _validated(s, key, "NEG")
    s.commit(key, "NEG")
    assert s.commit(key, "NEG") == "NEG"              # 幂等重放
    with pytest.raises(DataError, match="校验结果是"):
        s.commit(key, "POS")
    with pytest.raises(DataError, match="已有终态"):
        s.claim(key)                                   # 恢复时先查已提交结果


def test_semantic_label_needs_a_validation_receipt():
    """commit 不信任 outcome 字符串 —— 没有通过校验的提交就写不进去。"""
    s = Scheduler(projection(manifest()), library(), "r-base")
    key = ("d1", "vte_past")
    s.claim(key)
    with pytest.raises(DataError, match="没有通过校验的提交"):
        s.commit(key, "POS")
    with pytest.raises(DataError, match="尚未领取"):
        Scheduler(projection(manifest()), library(), "r-base").commit(key, "POS")


def test_fail_must_carry_a_technical_reason():
    s = Scheduler(projection(manifest()), library(), "r-base")
    key = ("d1", "vte_past")
    s.claim(key)
    with pytest.raises(DataError, match="FAIL 必须带原因码"):
        s.commit(key, "FAIL")
    assert s.commit(key, "FAIL", reason="BUDGET") == "FAIL"


def test_a_final_contract_error_can_reach_the_table():
    """最后一次仍是坏引文 —— 必须能出表,不许改记成 TIMEOUT 或删行。"""
    s = Scheduler(projection(manifest()), library(), "r-base")
    key = ("d1", "vte_past")
    lease = s.claim(key)
    with s.workspace(lease, RAW, budget()) as ws:
        ws.read_note()
        ws.confirm_sent(["L0001", "L0003"], truncated=False)
        last = ws.submit({"label": "POS", "basis": "SUPPORT",
                          "evidence": [{"unit": "L0001", "quote": "not present"}]},
                         repairable=False)
    assert (last["final_state"], last["error_code"]) == ("FAIL", "BAD_QUOTE")
    assert s.commit(key, last["final_state"], reason=last["error_code"]) == "FAIL"
    assert s.predictions()[0]["final_state"] == "FAIL"
    assert s.audit_rows()[0]["stop_reason"] == "BAD_QUOTE"


def test_predictions_refuse_to_fill_in_missing_rows():
    s = Scheduler(projection(manifest([("d1", "vte_past"), ("d2", "vte_past")],
                                      reference={("d1", "vte_past"): 1,
                                                 ("d2", "vte_past"): 0})),
                  library(), "r-base")
    _validated(s, ("d1", "vte_past"), "POS")
    s.commit(("d1", "vte_past"), "POS")
    with pytest.raises(DataError, match="不能把缺行直接补成 FAIL"):
        s.predictions()


def test_scheduler_never_exposes_the_reference():
    """预测端不可见参考值及缺失掩码(§1.1)。"""
    s = Scheduler(projection(manifest()), library(), "r-base")
    lease = s.claim(("d1", "vte_past"))
    ws = s.workspace(lease, RAW, budget())
    leaked = [a for a in dir(ws) if "gold" in a or "reference" in a]
    assert leaked == []
    assert "gold" not in ws.read_definition()
    assert all("gold" not in row and "patient_key" not in row
               for row in [{"run_id": "x", "split": "build", "doc_key": "d1",
                            "phenotype": "vte_past", "final_state": "POS"}])


def test_run_manifest_takes_versions_from_the_frozen_manifest():
    s = Scheduler(projection(manifest()), library(), "r-cand")
    doc = s.run_manifest(model={"id": "frozen-endpoint"}, budget=budget(),
                         roles=["predictor", "scorer"],
                         feedback={"build": "per_example", "val": "aggregate"})
    assert doc["expected_keys"] == 1
    assert doc["dataset_version"] == "v1" and doc["reference_sha256"] == "ref"
    assert doc["definition_revisions"]["vte_past"][0] == CARD["revision"]


def test_unknown_run_id_rejected():
    with pytest.raises(DataError, match="不在清单声明的两个之内"):
        Scheduler(projection(manifest()), library(), "r-other")
