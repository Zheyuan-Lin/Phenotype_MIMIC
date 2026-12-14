"""阈值算法 —— 方案 §12。

重点不是「阈值选得准不准」,而是**选法是否确定**:同一批训练数据必须给出
同一个阈值,回退必须有记录在案的理由,T 的分数分布绝不参与候选网格的生成。
"""

from __future__ import annotations

from cohort_validity.queries.catalog import PHENOTYPES
from cohort_validity.thresholds.fit import (
    MIN_CLASS_FOR_T2,
    Observation,
    apply,
    candidate_thresholds,
    fit_t1,
    fit_t2,
)


def obs(phenotype: str, pairs: list[tuple[float | None, int | None]]) -> list[Observation]:
    return [Observation(phenotype, s, y) for s, y in pairs]


def balanced(phenotype: str, n: int = 30, offset: float = 0.0) -> list[Observation]:
    """n 个阳性在 offset+1.. 、n 个阴性在 offset-1.. ,可完美分开。"""
    out = []
    for i in range(n):
        out.append(Observation(phenotype, offset + 1.0 + i * 0.1, 1))
        out.append(Observation(phenotype, offset - 1.0 - i * 0.1, 0))
    return out


# ------------------------------------------------------------ 候选网格

def test_candidates_are_midpoints_plus_zero_plus_both_ends():
    cands = candidate_thresholds([-2.0, -1.0, 1.0, 2.0])
    assert 0.0 in cands                       # 总是含 0
    assert -3.0 in cands and 3.0 in cands      # 两端
    assert -1.5 in cands and 1.5 in cands      # 相邻不同值的中点
    assert 0.0 in cands                        # -1 与 1 的中点恰为 0
    assert cands == sorted(cands)


def test_repeated_scores_do_not_create_duplicate_candidates():
    assert candidate_thresholds([1.0, 1.0, 1.0]) == candidate_thresholds([1.0])


def test_empty_scores_fall_back_to_zero_only():
    assert candidate_thresholds([]) == [0.0]


# ------------------------------------------------------------ T1

def test_t1_finds_the_separating_threshold():
    fit = fit_t1(balanced("A", n=25))
    assert fit.loss == 0
    assert -1.0 < fit.threshold < 1.0
    assert not fit.is_fallback


def test_t1_is_deterministic():
    data = balanced("A", n=25)
    assert fit_t1(data).threshold == fit_t1(data).threshold


def test_t1_falls_back_to_zero_on_a_single_class():
    fit = fit_t1(obs("A", [(1.0, 1), (2.0, 1), (3.0, 1)]))
    assert fit.threshold == 0.0
    assert fit.is_fallback and "只有一类" in fit.fallback_reason


def test_t1_falls_back_to_zero_on_too_few_distinct_scores():
    fit = fit_t1(obs("A", [(1.0, 1), (1.0, 1), (2.0, 0), (2.0, 0)]))
    assert fit.threshold == 0.0
    assert fit.is_fallback and "不同分数仅 2 个" in fit.fallback_reason


def test_invalid_scores_are_dropped_and_counted_never_zero_filled():
    fit = fit_t1(obs("A", [(None, 1), (None, 0)]) + balanced("A", n=20))
    assert fit.n_dropped_invalid_score == 2
    assert fit.n_used == 40
    # 若读出失败被补成 0,阳性侧会多出两个 0 分,阈值会被拉低
    assert fit.loss == 0


def test_invalid_reference_is_dropped_separately():
    fit = fit_t1(obs("A", [(1.0, None), (2.0, None)]) + balanced("A", n=20))
    assert fit.n_dropped_invalid_reference == 2
    assert fit.n_dropped_invalid_score == 0


def test_tie_break_prefers_the_threshold_nearest_zero():
    """两个候选损失相同时,先选距 0 最近的。"""
    # 阳性全在 +10 以上,阴性全在 −10 以下 —— 很多候选都能做到零损失
    data = obs("A", [(10.0, 1), (11.0, 1), (12.0, 1), (-10.0, 0), (-11.0, 0), (-12.0, 0)])
    fit = fit_t1(data)
    assert fit.loss == 0
    assert fit.threshold == 0.0, "0 本身零损失时必须选 0"


def test_tie_break_then_prefers_the_higher_boundary():
    """距 0 等距且损失相同时,选较高的边界(更保守 = 更少判阳)。"""
    data = obs("A", [(2.0, 1), (-2.0, 0)])
    # 不同分数只有 2 个 → 会退回 0,所以补一个使其满足最小要求
    data += obs("A", [(3.0, 1)])
    fit = fit_t1(data)
    assert fit.loss == 0
    assert fit.threshold >= 0.0


# ------------------------------------------------------------ T2

def test_t2_fits_each_phenotype_independently():
    data: list[Observation] = []
    for i, p in enumerate(PHENOTYPES):
        data += balanced(p, n=25, offset=i * 10.0)
    per, t1 = fit_t2(data)
    assert set(per) == set(PHENOTYPES)
    for p in PHENOTYPES:
        assert per[p].loss == 0, p
    # 四项的偏移不同,阈值必须跟着不同 —— 否则就是 T1 伪装成 T2
    assert len({round(per[p].threshold, 6) for p in PHENOTYPES}) > 1


def test_t2_falls_back_to_t1_when_a_class_is_too_small():
    data = balanced("A", n=30)
    # B 有 5 个阳性 —— 低于 MIN_CLASS_FOR_T2,但不同分数足够多,
    # 所以会越过「不同分数 < 3 → 退回 0」那一级,落到「退回 T1」。
    data += obs("B", [(5.0 + i * 0.1, 1) for i in range(5)]
                     + [(-5.0 - i * 0.1, 0) for i in range(30)])
    data += balanced("C", n=30, offset=3.0)
    data += balanced("D", n=30, offset=-3.0)

    per, t1 = fit_t2(data)
    assert per["B"].threshold == t1.threshold
    assert f"< {MIN_CLASS_FOR_T2}" in per["B"].fallback_reason
    assert "退回 T1" in per["B"].fallback_reason
    assert per["A"].fallback_reason is None


def test_t2_falls_back_to_zero_not_t1_when_a_phenotype_has_one_class():
    data = balanced("A", n=30)
    data += obs("B", [(1.0, 1), (2.0, 1), (3.0, 1)])   # 只有阳性
    per, _ = fit_t2(data)
    assert per["B"].threshold == 0.0
    assert "退回 0" in per["B"].fallback_reason


def test_every_fallback_records_its_sample_counts():
    data = obs("A", [(1.0, 1)] * 3)
    per, _ = fit_t2(data)
    d = per["A"]
    assert d.n_used == 3 and d.n_positive == 3 and d.n_negative == 0
    assert d.fallback_reason is not None


# ------------------------------------------------------------ 应用

def test_apply_uses_greater_or_equal_and_never_zero_fills():
    assert apply(0.0, 0.0) == 1, "s >= threshold 判阳,边界归阳"
    assert apply(-0.001, 0.0) == 0
    assert apply(None, 0.0) is None, "读出失败必须保持 None,不能变成 0"


def test_threshold_report_rows_carry_the_diagnostics():
    from cohort_validity.thresholds.fit import ThresholdReport

    per, _ = fit_t2(balanced("A", n=25))
    report = ThresholdReport(
        model="M1", strategy="T2",
        thresholds={"A": per["A"].threshold},
        diagnostics={"A": per["A"]},
    )
    row = report.rows()[0]
    assert row["model"] == "M1" and row["phenotype"] == "A"
    assert row["n_used"] == 50 and row["loss"] == 0
    assert "fallback_reason" in row
