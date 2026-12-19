"""审查 2026-12-18 的每一项发现对应一条回归测试。

审查复跑脚本见 ~/Desktop/EvoPheno_Metrics_Audit/。那 14 项 OPEN 和 2 个 DEMO
在这里各有一条断言,任何一项倒退都会红。
"""

import json
import pathlib

import pytest

from evopheno import (DataError, build, classify, completeness, evaluate,
                      from_rows, predictions_from_rows, score, unify,
                      write_reports)

SCOPE = ("A",)
META = {"dataset_version": "v1", "split": "build", "reference_sha256": "abc",
        "baseline_run_id": "r-base", "candidate_run_id": "r-cand",
        "scoring_version": "test"}


def manifest(keys, reference=None, patient_of=None, scope=SCOPE, meta=None,
             states=None):
    states = states or {}
    return build(
        scope=scope,
        tasks=[(d, p, states.get((d, p), "ENABLED")) for d, p in keys],
        patient_of=patient_of or {d: f"pat-{d}" for d, _ in keys},
        reference=reference or {k: 0 for k in keys},
        meta={**META, **(meta or {})})


def preds(keys, state, run_id, split="build"):
    return [{"run_id": run_id, "split": split, "doc_key": d, "phenotype": p,
             "final_state": state} for d, p in keys]


# --------------------------------------------------- P0 ① 两侧同时漏行

def test_shared_omission_is_rejected():
    """审查头号问题:两侧同漏一行曾让 ΔF1 从 −13.33pp 翻成 +33.33pp。"""
    keys = [("d1", "A"), ("d2", "A"), ("d3", "A")]
    m = manifest(keys, reference={("d1", "A"): 1, ("d2", "A"): 1, ("d3", "A"): 0})
    kept = keys[:1] + keys[2:]                       # 两侧都漏掉 d2
    with pytest.raises(DataError, match="与清单不符"):
        unify(preds(kept, "POS", "r-base"), preds(kept, "NEG", "r-cand"), m)


def test_shared_extra_row_is_rejected():
    keys = [("d1", "A")]
    m = manifest(keys)
    extra = keys + [("d9", "A")]
    with pytest.raises(DataError, match="不在启用任务清单里"):
        unify(preds(extra, "NEG", "r-base"), preds(extra, "NEG", "r-cand"), m)


def test_expected_keys_comes_from_manifest_not_received_rows(tmp_path):
    keys = [("d1", "A"), ("d2", "A")]
    m = manifest(keys)
    out = evaluate(preds(keys, "NEG", "r-base"), preds(keys, "NEG", "r-cand"), m, fingerprints=None)
    doc = json.loads((write_reports(out, m, tmp_path / "r")[1]).read_text())
    assert doc["expected_keys"] == m["k"] == 2
    assert "received_keys" in doc


# --------------------------------------------------- P0 ② 参考必须独立

def test_predictions_may_not_carry_gold():
    keys = [("d1", "A")]
    m = manifest(keys)
    bad = [{**r, "gold": 1} for r in preds(keys, "POS", "r-base")]
    with pytest.raises(DataError, match="参考只能由受控参考表关联"):
        unify(bad, preds(keys, "POS", "r-cand"), m)


def test_predictions_may_not_carry_patient_identity():
    keys = [("d1", "A")]
    m = manifest(keys)
    bad = [{**r, "patient_key": "pX"} for r in preds(keys, "POS", "r-cand")]
    with pytest.raises(DataError, match="只有评分器可以关联患者"):
        unify(preds(keys, "POS", "r-base"), bad, m)


def test_reference_row_must_exist_even_when_missing():
    """显式 MISSING 合法,缺行不合法 —— 两者混用会让漏数伪装成缺参考。"""
    keys = [("d1", "A"), ("d2", "A")]
    with pytest.raises(DataError, match="参考表缺"):
        manifest(keys, reference={("d1", "A"): 0})
    assert manifest(keys, reference={("d1", "A"): 0, ("d2", "A"): None})["k"] == 2


# --------------------------------------------------- P0 ③ 入口校验

@pytest.mark.parametrize("bad, match", [
    ({"scope": ()}, "scope 为空"),
    ({"scope": ("A", "A")}, "含重复表型"),
])
def test_scope_is_validated(bad, match):
    with pytest.raises(DataError, match=match):
        manifest([("d1", "A")], **bad)


def test_empty_document_key_rejected():
    with pytest.raises(DataError, match="doc_key 必须是非空字符串"):
        manifest([("", "A")])


def test_missing_patient_value_rejected():
    with pytest.raises(DataError, match="patient_key"):
        manifest([("d1", "A")], patient_of={"d1": None})


def test_declared_phenotype_with_no_task_rejected():
    with pytest.raises(DataError, match="没有任何启用任务"):
        manifest([("d1", "A")], scope=("A", "B"))


def test_disabled_task_may_not_be_scored():
    keys = [("d1", "A"), ("d2", "A")]
    m = manifest(keys, states={("d2", "A"): "DISABLED"})
    with pytest.raises(DataError, match="DISABLED"):
        unify(preds(keys, "NEG", "r-base"), preds(keys, "NEG", "r-cand"), m)


def test_mixed_run_id_rejected():
    keys = [("d1", "A")]
    m = manifest(keys)
    mixed = preds(keys, "NEG", "r-other")
    with pytest.raises(DataError, match="混入了运行号"):
        unify(mixed, preds(keys, "NEG", "r-cand"), m)


def test_mixed_split_rejected():
    keys = [("d1", "A")]
    m = manifest(keys)
    with pytest.raises(DataError, match="分区为"):
        unify(preds(keys, "NEG", "r-base", split="test"),
              preds(keys, "NEG", "r-cand"), m)


def test_same_run_id_on_both_sides_rejected():
    with pytest.raises(DataError, match="两个运行号相同"):
        manifest([("d1", "A")], meta={"candidate_run_id": "r-base"})


# --------------------------------------------------- P1 低层函数自守

def test_classify_rejects_invalid_state_and_gold():
    with pytest.raises(DataError, match="终态非法"):
        classify("MAYBE", 0)
    with pytest.raises(DataError, match="缺参考的键不参与分类"):
        classify("POS", None)


def test_score_rejects_rows_outside_scope_and_repeated_scope():
    rows = [{"patient_key": "p", "doc_key": "d", "phenotype": "B",
             "gold": 0, "baseline": "NEG", "candidate": "NEG"}]
    with pytest.raises(DataError, match="范围之外"):
        score(rows, ("A",))
    with pytest.raises(DataError, match="含重复表型"):
        score([], ("A", "A"))


def test_check_margins_uses_the_rows_it_was_given():
    """原先 rows 参数没被用上:边际相同但配对不同的表能蒙混过关。"""
    from evopheno import check_margins, paired
    keys = [("d1", "A"), ("d2", "A")]
    m = manifest(keys, reference={("d1", "A"): 1, ("d2", "A"): 0})
    rows = unify(preds(keys, "POS", "r-base"), preds(keys, "NEG", "r-cand"), m)
    scores = score(rows, SCOPE)
    result = paired(rows, scores)
    other = [{**rows[0], "baseline": "NEG"}, {**rows[1], "candidate": "POS"}]
    with pytest.raises(DataError, match="来自另一批数据"):
        check_margins(other, scores, result)


def test_identical_margins_from_a_different_batch_are_caught():
    """审查的原例:两批数据边际完全相同,只有配对不同。

    rows2 的真实配对是 0 纠正 0 改坏;other 的是 1 纠正 1 改坏。两批的 C/E/U/X
    边际一模一样,所以光比边际过不了关 —— 要靠输入摘要。
    """
    from evopheno import check_margins, paired, transition
    keys = [("d1", "A"), ("d2", "A")]
    m = manifest(keys, reference={("d1", "A"): 1, ("d2", "A"): 1})
    rows2 = unify([{**preds([keys[0]], "POS", "r-base")[0]},
                   {**preds([keys[1]], "NEG", "r-base")[0]}],
                  [{**preds([keys[0]], "POS", "r-cand")[0]},
                   {**preds([keys[1]], "NEG", "r-cand")[0]}], m)
    other = [{**rows2[0], "candidate": "NEG"}, {**rows2[1], "candidate": "POS"}]

    margins = lambda rs, run: [sum(r) for r in transition(rs, run, run)]  # noqa: E731
    assert margins(rows2, "baseline") == margins(other, "baseline")
    assert margins(rows2, "candidate") == margins(other, "candidate")

    scores = score(rows2, SCOPE)
    with pytest.raises(DataError, match="来自另一批数据"):
        check_margins(other, scores, paired(other, scores))


def test_resource_change_is_whitelisted_and_finite(tmp_path):
    keys = [("d1", "A")]
    m = manifest(keys)
    out = evaluate(preds(keys, "NEG", "r-base"), preds(keys, "NEG", "r-cand"), m, fingerprints=None)
    with pytest.raises(DataError, match="白名单之外"):
        write_reports(out, m, tmp_path / "a", {"raw_log": [1]})
    with pytest.raises(DataError, match="不是有限数值"):
        write_reports(out, m, tmp_path / "b", {"latency_seconds": float("inf")})


def test_failed_publish_leaves_no_mixed_reports(tmp_path, monkeypatch):
    """第二份写失败时,第一份不得已经就位 —— 原先顺序覆盖会留下新旧混合。"""
    keys = [("d1", "A")]
    m = manifest(keys)
    out = evaluate(preds(keys, "NEG", "r-base"), preds(keys, "NEG", "r-cand"), m, fingerprints=None)
    target = tmp_path / "reports"
    write_reports(out, m, target)
    first = json.loads((target / "scores.json").read_text())

    with pytest.raises(DataError):
        write_reports(out, m, target, {"input_tokens": float("nan")})
    assert json.loads((target / "scores.json").read_text()) == first
    assert sorted(p.name for p in target.iterdir()) == ["paired.json", "scores.json"]
    assert not [p for p in tmp_path.iterdir() if p.name.startswith(".reports-")]


# --------------------------------------------------- DEMO 一:同覆盖的虚假 F1

def test_relocated_abstention_raises_f1_without_any_fix():
    """四项金标 1,0,0,1;原版 POS,POS,NEG,UNKNOWN;候选 POS,UNKNOWN,NEG,NEG。

    F1 升 16.67pp,覆盖、正确数、已答风险全部不变,纠正与改坏都是 0。
    报告阳性集合 F1 的改善合理,**宣称净纠错没有证据** —— 所以
    `net_correction_claimable` 必须为假,三类流向必须单列。
    """
    keys = [("d1", "A"), ("d2", "A"), ("d3", "A"), ("d4", "A")]
    m = manifest(keys, reference=dict(zip(keys, (1, 0, 0, 1))))
    base = [{**r, "final_state": s} for r, s in
            zip(preds(keys, "", "r-base"), ("POS", "POS", "NEG", "UNKNOWN"))]
    cand = [{**r, "final_state": s} for r, s in
            zip(preds(keys, "", "r-cand"), ("POS", "UNKNOWN", "NEG", "NEG"))]
    out = evaluate(base, cand, m, fingerprints=None)

    b, c = out["pooled"]["baseline"], out["pooled"]["candidate"]
    assert (b["f1"], c["f1"]) == (0.5, 2 / 3)
    assert b["coverage"] == c["coverage"] == 0.75
    assert b["correct"] == c["correct"] == 2
    assert b["risk"] == c["risk"] == 1 / 3

    p = out["paired"]
    assert (p["fixes"], p["harms"], p["net_all"]) == (0, 0, 0)
    assert p["overall_net_improved"] is False
    assert p["error_to_abstain"] == 1 and p["abstain_to_error"] == 1


# --------------------------------------------------- DEMO 二:文书级完整性

def test_scattered_unknowns_are_distinguished_by_complete_note_rate():
    """32 份小结 × 16 项,两版各 16 个 UNKNOWN:集中在 1 份 vs 分散到 16 份。

    逐表型与合并的全部评分指标相同,答齐的小结数 31/32 vs 16/32。
    """
    phenos = tuple(f"S{i:02d}" for i in range(1, 17))
    docs = [f"d{i:02d}" for i in range(32)]
    keys = [(d, p) for d in docs for p in phenos]
    m = manifest(keys, reference={k: 0 for k in keys}, scope=phenos)

    def side(unknown_keys, run_id):
        return [{"run_id": run_id, "split": "build", "doc_key": d, "phenotype": p,
                 "final_state": "UNKNOWN" if (d, p) in unknown_keys else "NEG"}
                for d, p in keys]

    concentrated = {(docs[0], p) for p in phenos}
    scattered = {(docs[i], phenos[i]) for i in range(16)}
    out = evaluate(side(concentrated, "r-base"), side(scattered, "r-cand"), m, fingerprints=None)

    assert out["pooled"]["baseline"]["unknown_rate"] == \
        out["pooled"]["candidate"]["unknown_rate"]
    assert out["macro_f1"]["baseline"] == out["macro_f1"]["candidate"]
    for p in phenos:
        assert out["by_phenotype"][p]["baseline"] == out["by_phenotype"][p]["candidate"]

    comp = out["completeness"]
    assert comp["baseline"]["complete_notes"] == 31
    assert comp["candidate"]["complete_notes"] == 16
    assert comp["baseline"]["complete_note_rate"] == 31 / 32
    assert comp["candidate"]["complete_note_rate"] == 0.5
    assert comp["baseline"]["incomplete_patients"] == 1
    assert comp["candidate"]["incomplete_patients"] == 16


# --------------------------------------------------- 暂缓项:接口在,实现不在

def test_deferred_interfaces_refuse_rather_than_return_a_number():
    """Bootstrap 与资源校验暂缓 —— 调用必须报错,不能悄悄返回看似合理的数。"""
    from evopheno import paired_bootstrap, verify_resources
    keys = [("d1", "A")]
    m = manifest(keys)
    rows = unify(preds(keys, "NEG", "r-base"), preds(keys, "NEG", "r-cand"), m)
    with pytest.raises(NotImplementedError, match="只报告点估计"):
        paired_bootstrap(rows, SCOPE)
    with pytest.raises(NotImplementedError, match="不是核验过的事实"):
        verify_resources([], m)
