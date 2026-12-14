"""分解恒等式 —— 方案 §14(E09)与 §15(E10)。

这些等式是论文机制分析的骨架。它们不是近似:在同一批记录、同一掩码下必须
**精确**成立。任何一条不成立都意味着上游的计数或分母出了问题,而不是「数值
误差」。
"""

from __future__ import annotations

import itertools
import random

import pytest

from cohort_validity.metrics.cohort import Record, score_query
from cohort_validity.metrics.decompose import (
    MembershipSplit,
    decompose_pair,
    leave_one_phenotype_out,
    membership_split,
    permute_error_placement,
)
from cohort_validity.metrics.estimates import (
    comorbidity,
    odds_ratio,
    proportion,
    proportion_difference,
    substitution_diagnostic,
)
from cohort_validity.queries.catalog import BY_ID, CATALOG, PHENOTYPES, all_label_combinations

ALL_COMBOS = all_label_combinations()


def _rec(i, ref, pred):
    return Record(f"r{i:05d}", f"p{i:05d}", dict(ref), dict(pred))


# ----------------------------------------------------------- E09a

@pytest.mark.parametrize("fp,fn", list(itertools.product(range(0, 40, 7), repeat=2)))
def test_hidden_membership_error_identity(fp, fn):
    """M − |B| 必须恒等于 2·min(FP, FN)。"""
    split = MembershipSplit(fp=fp, fn=fn)
    split.check_identity()
    assert split.membership_error == fp + fn
    assert split.size_bias == fp - fn
    assert split.hidden == 2 * min(fp, fn)


def test_hidden_error_is_exactly_the_compensating_pairs():
    """15 误纳 + 15 漏纳:人数偏差 0,隐藏成员错误 30 —— 全部被人数掩盖。"""
    split = MembershipSplit(fp=15, fn=15)
    assert split.size_bias == 0
    assert split.hidden == 30 == split.membership_error


def test_membership_split_reads_off_a_real_score():
    on = {"A": 1, "B": 1, "C": 0, "D": 0}
    off = {"A": 0, "B": 0, "C": 0, "D": 0}
    records = (
        [_rec(i, off, on) for i in range(15)]
        + [_rec(100 + i, on, off) for i in range(15)]
        + [_rec(200 + i, on, on) for i in range(85)]
    )
    split = membership_split(score_query(records, BY_ID["Q01"]))
    assert (split.fp, split.fn, split.hidden) == (15, 15, 30)


def test_negative_counts_are_refused_at_construction():
    """恒等式 M−|B| = 2·min(FP,FN) 对任意实数都成立,所以它本身无法证伪。

    真正能守住的不变量是计数非负 —— 出现负的 FP/FN 说明上游掩码或分母算错了,
    而那时恒等式照样「成立」,不会报警。所以把关卡放在构造处。
    """
    MembershipSplit(fp=0, fn=0).check_identity()
    with pytest.raises(ValueError, match="不能为负"):
        MembershipSplit(fp=5, fn=-1)
    with pytest.raises(ValueError, match="不能为负"):
        MembershipSplit(fp=-2, fn=3)


# ----------------------------------------------------------- E09b

@pytest.mark.parametrize("a,b", list(itertools.combinations(PHENOTYPES, 2)))
def test_pair_decomposition_identity_on_the_full_grid(a, b):
    """E_AND + E_OR = e_a + e_b − 2S,在 256 种组合上逐对验证。"""
    records = [
        _rec(i, ref, pred)
        for i, (ref, pred) in enumerate(itertools.product(ALL_COMBOS, ALL_COMBOS))
    ]
    decomposition = decompose_pair(records, a, b)
    decomposition.check_identity()
    assert decomposition.e_and + decomposition.e_or == (
        decomposition.e_a + decomposition.e_b - 2 * decomposition.swaps
    )


def test_pair_decomposition_identity_on_random_samples():
    rng = random.Random(20261214)
    for _ in range(40):
        records = []
        for i in range(rng.randint(5, 120)):
            ref = {p: rng.randint(0, 1) for p in PHENOTYPES}
            pred = {p: rng.randint(0, 1) for p in PHENOTYPES}
            records.append(_rec(i, ref, pred))
        for a, b in itertools.combinations(PHENOTYPES, 2):
            decompose_pair(records, a, b).check_identity()


def test_swaps_capture_the_compensating_direction():
    """参考 10 / 预测 01 是一次互换:两项标签都错,AND 与 OR 却都对。"""
    records = [_rec(0, {"A": 1, "B": 0, "C": 0, "D": 0},
                       {"A": 0, "B": 1, "C": 0, "D": 0})]
    d = decompose_pair(records, "A", "B")
    assert d.swaps == 1
    assert (d.e_a, d.e_b) == (1, 1)
    assert (d.e_and, d.e_or) == (0, 0), "互换在 AND 和 OR 上同时消失"
    d.check_identity()


def test_pair_decomposition_refuses_nested_or_identical_input():
    records = [_rec(0, ALL_COMBOS[0], ALL_COMBOS[0])]
    with pytest.raises(ValueError, match="两个不同的表型"):
        decompose_pair(records, "A", "A")
    with pytest.raises(KeyError, match="未知表型"):
        decompose_pair(records, "A", "Z")


# ----------------------------------------------------------- E09c/E09d

def test_permutation_preserves_fp_and_fn_counts():
    rng = random.Random(7)
    records = []
    for i in range(80):
        ref = {p: rng.randint(0, 1) for p in PHENOTYPES}
        pred = dict(ref)
        for p in PHENOTYPES:
            if rng.random() < 0.15:
                pred[p] = 1 - pred[p]
        records.append(_rec(i, ref, pred))

    result = permute_error_placement(records, BY_ID["Q01"], n_permutations=200, seed=1)
    assert result.n_permutations == 200
    assert result.interval[0] <= result.permuted_median <= result.interval[1]
    assert result.observed >= 0


def test_leave_one_phenotype_out_suppresses_share_on_tiny_baseline():
    records = [_rec(i, c, c) for i, c in enumerate(ALL_COMBOS)]   # 零失败
    out = leave_one_phenotype_out(records, CATALOG)
    for p in PHENOTYPES:
        assert out[p]["failures_baseline"] == 0
        assert out[p]["share"] is None
        assert "不稳定" in out[p]["share_suppressed_reason"]


def test_leave_one_phenotype_out_counts_remaining_queries():
    records = [_rec(i, c, c) for i, c in enumerate(ALL_COMBOS)]
    out = leave_one_phenotype_out(records, CATALOG)
    # A 参与 Q01、Q03、Q05、Q06、Q07、Q08 → 移除后只剩 Q02、Q04
    assert out["A"]["queries_remaining"] == 2
    # C 只参与 Q04 与 Q07 → 移除后剩 6 条
    assert out["C"]["queries_remaining"] == 6


# ----------------------------------------------------------- E10

def test_substitution_contributions_sum_exactly_to_total_bias():
    rng = random.Random(271828)
    for _ in range(50):
        records = []
        for i in range(rng.randint(40, 200)):
            ref = {p: rng.randint(0, 1) for p in PHENOTYPES}
            pred = dict(ref)
            for p in PHENOTYPES:
                if rng.random() < 0.2:
                    pred[p] = 1 - pred[p]
            records.append(_rec(i, ref, pred))

        diag = substitution_diagnostic(records, outcome="A", condition="B")
        if diag is None:
            continue
        diag.check_identity()
        total = diag.enrolment_contribution + diag.measurement_contribution
        assert total == pytest.approx(diag.total_bias, abs=1e-12)


def test_perfect_prediction_gives_zero_bias_in_every_component():
    records = [_rec(i, c, c) for i, c in enumerate(ALL_COMBOS)]
    diag = substitution_diagnostic(records, outcome="A", condition="B")
    assert diag is not None
    assert diag.total_bias == 0
    assert diag.enrolment_contribution == 0
    assert diag.measurement_contribution == 0
    assert diag.interaction == 0


def test_contributions_can_cancel_while_each_is_nonzero():
    """总偏差为零不代表两个环节都没错 —— 这是分开报告的全部理由。"""
    rng = random.Random(99)
    found = False
    for _ in range(400):
        records = []
        for i in range(120):
            ref = {p: rng.randint(0, 1) for p in PHENOTYPES}
            pred = dict(ref)
            for p in PHENOTYPES:
                if rng.random() < 0.25:
                    pred[p] = 1 - pred[p]
            records.append(_rec(i, ref, pred))
        d = substitution_diagnostic(records, outcome="A", condition="B")
        if d is None:
            continue
        d.check_identity()
        if (abs(d.total_bias) < 0.02
                and abs(d.enrolment_contribution) > 0.02
                and abs(d.measurement_contribution) > 0.02):
            found = True
            break
    assert found, "未能构造出两项贡献相互抵消的样本 —— 检查随机种子或容差"


def test_proportion_and_comorbidity_denominators_are_explicit():
    records = [
        _rec(0, {"A": 1, "B": 1, "C": 0, "D": 0}, {"A": 1, "B": 1, "C": 0, "D": 0}),
        _rec(1, {"A": 0, "B": 1, "C": 0, "D": 0}, {"A": 1, "B": 1, "C": 0, "D": 0}),
        _rec(2, {"A": None, "B": 1, "C": 0, "D": 0}, {"A": 1, "B": 1, "C": 0, "D": 0}),
    ]
    ref_a = proportion(records, "A", "reference")
    assert (ref_a.positives, ref_a.decidable) == (1, 2), "U/M 不进分母,也不算 0"

    com = comorbidity(records, outcome="A", condition="B", side="reference")
    assert (com.numerator, com.denominator) == (1, 2)
    assert com.sparse, "分母 < 30 必须标为稀疏"

    diff = proportion_difference(records, "A")
    assert diff["absolute_pp"] == pytest.approx(50.0)


def test_zero_cell_suppresses_finite_log_or():
    records = [
        _rec(i, {"A": 1, "B": 1, "C": 0, "D": 0}, {"A": 1, "B": 1, "C": 0, "D": 0})
        for i in range(10)
    ]
    orr = odds_ratio(records, "A", "B", "reference")
    assert orr.has_zero_cell
    assert orr.log_or() is None, "零格不报常规有限 log OR"
    assert orr.log_or_haldane() == pytest.approx(
        __import__("math").log((10.5 * 0.5) / (0.5 * 0.5))
    )
    assert orr.sparse
