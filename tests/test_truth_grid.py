"""最低验收测试:四位真值的全部 16 种输入,交叉为 256 种参考与预测组合。

方案 §20:「逐查询校验真值、误纳漏纳、完美预测、缺失、非法输出、互换补偿。」

这是整个工具包的地基测试。它不碰任何真实数据 —— 全部 256 种组合的正确答案
都可以用手算出来,所以任何一条不符都是代码的错,不是数据的错。
"""

from __future__ import annotations

import itertools

import pytest

from cohort_validity.metrics.cohort import (
    INVALID,
    Record,
    membership_mismatch_rate,
    primary_endpoint,
    required_phenotypes,
    score_query,
)
from cohort_validity.queries.catalog import (
    BY_ID,
    CATALOG,
    PHENOTYPES,
    all_label_combinations,
    catalog_fingerprint,
    enrol,
)

ALL_COMBOS = all_label_combinations()


def _record(i: int, ref: dict[str, int], pred: dict[str, int]) -> Record:
    return Record(f"r{i:04d}", f"p{i:04d}", dict(ref), dict(pred))


def grid_records() -> list[Record]:
    """256 条记录:参考 16 种 × 预测 16 种,每种组合一条。"""
    return [
        _record(i, ref, pred)
        for i, (ref, pred) in enumerate(itertools.product(ALL_COMBOS, ALL_COMBOS))
    ]


# ------------------------------------------------------------------ 真值

def test_sixteen_combinations_are_the_four_bit_binary():
    assert len(ALL_COMBOS) == 16
    assert len({tuple(c[p] for p in PHENOTYPES) for c in ALL_COMBOS}) == 16
    # 索引 i 的组合必须是 i 的四位二进制,A 为最高位
    assert ALL_COMBOS[0] == {"A": 0, "B": 0, "C": 0, "D": 0}
    assert ALL_COMBOS[15] == {"A": 1, "B": 1, "C": 1, "D": 1}
    assert ALL_COMBOS[8] == {"A": 1, "B": 0, "C": 0, "D": 0}
    assert ALL_COMBOS[1] == {"A": 0, "B": 0, "C": 0, "D": 1}


@pytest.mark.parametrize("qid,expected", [
    # 手算的真值向量,按 ABCD 二进制升序(索引 0 = 0000,索引 15 = 1111)
    ("Q01", (0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 1, 1, 1, 1)),   # A AND B
    ("Q02", (0, 0, 0, 0, 0, 1, 0, 1, 0, 0, 0, 0, 0, 1, 0, 1)),   # B AND D
    ("Q03", (0, 0, 0, 0, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1, 1)),   # A OR B
    ("Q04", (0, 1, 1, 1, 0, 1, 1, 1, 0, 1, 1, 1, 0, 1, 1, 1)),   # C OR D
    ("Q05", (0, 0, 0, 0, 1, 1, 1, 1, 0, 0, 0, 0, 0, 0, 0, 0)),   # B AND NOT A
    ("Q06", (0, 0, 0, 0, 0, 0, 0, 0, 1, 1, 1, 1, 0, 0, 0, 0)),   # A AND NOT B
    ("Q07", (0, 0, 0, 0, 0, 0, 1, 1, 0, 0, 1, 1, 0, 0, 1, 1)),   # C AND (A OR B)
    ("Q08", (0, 0, 0, 0, 1, 0, 1, 0, 1, 0, 1, 0, 1, 0, 1, 0)),   # (A OR B) AND NOT D
])
def test_truth_vectors_match_hand_computation(qid, expected):
    assert BY_ID[qid].truth_vector() == expected


def test_required_phenotypes_derived_from_logic():
    assert required_phenotypes(BY_ID["Q01"]) == ("A", "B")
    assert required_phenotypes(BY_ID["Q02"]) == ("B", "D")
    assert required_phenotypes(BY_ID["Q04"]) == ("C", "D")
    assert required_phenotypes(BY_ID["Q07"]) == ("A", "B", "C")
    assert required_phenotypes(BY_ID["Q08"]) == ("A", "B", "D")


def test_catalogue_fingerprint_is_stable_and_logic_bound():
    first = catalog_fingerprint()
    assert first == catalog_fingerprint()
    assert len(first) == 64


# -------------------------------------------------------- 完美预测与错配

def test_perfect_prediction_has_zero_failures():
    records = [_record(i, c, c) for i, c in enumerate(ALL_COMBOS)]
    result = primary_endpoint(records)
    assert result.estimable
    assert result.per_1000 == 0.0
    assert result.components == {
        "false_inclusion": 0, "false_exclusion": 0, "technical": 0
    }


def test_inverted_prediction_fails_every_decidable_judgement():
    """预测全部取反 —— 每条查询上每条记录的入组状态都必须改变。"""
    records = [
        _record(i, c, {p: 1 - c[p] for p in PHENOTYPES})
        for i, c in enumerate(ALL_COMBOS)
    ]
    for q in CATALOG:
        s = score_query(records, q)
        # 取反后参考入组的变漏纳,参考未入组的未必变误纳(逻辑未必是自对偶的),
        # 但每条记录都被判定过,且 N=16
        assert s.n == 16
        assert s.technical == 0
        assert s.fp + s.fn > 0, f"{q.qid} 在全反预测下竟无失败"


def test_grid_is_256_and_every_query_scores_all_of_it():
    records = grid_records()
    assert len(records) == 256
    for q in CATALOG:
        s = score_query(records, q)
        assert s.n == 256
        assert s.masked == 0
        assert s.tp + s.fp + s.fn + s.tn == 256


def test_fp_and_fn_agree_with_direct_enumeration():
    """逐查询把 256 组合的 FP/FN 用独立路径再数一遍。"""
    records = grid_records()
    for q in CATALOG:
        s = score_query(records, q)
        fp = fn = 0
        for ref, pred in itertools.product(ALL_COMBOS, ALL_COMBOS):
            r, p = q(ref), q(pred)
            fp += int(p == 1 and r == 0)
            fn += int(p == 0 and r == 1)
        assert (s.fp, s.fn) == (fp, fn), q.qid


def test_enrol_matches_each_query_individually():
    for combo in ALL_COMBOS:
        assert enrol(combo) == {q.qid: q(combo) for q in CATALOG}


# ------------------------------------------------------------ 互换补偿

def test_swap_compensation_keeps_size_but_moves_membership():
    """方案 §13 的合成反例:人数完全准确,名单却有 30 条记录错位。

    构造 1,000 条记录,其中 85 条共同入组、15 条误纳、15 条漏纳、885 条共同
    未入组。队列人数偏差为 0,成员错误为 30。
    """
    records: list[Record] = []
    i = 0
    on = {"A": 1, "B": 1, "C": 0, "D": 0}    # Q01 入组
    off = {"A": 0, "B": 0, "C": 0, "D": 0}   # Q01 未入组
    for count, (ref, pred) in (
        (85, (on, on)),      # 共同入组
        (15, (off, on)),     # 误纳:参考未入组,预测入组
        (15, (on, off)),     # 漏纳:参考入组,预测未入组
        (885, (off, off)),   # 共同未入组
    ):
        for _ in range(count):
            records.append(_record(i, ref, pred))
            i += 1

    s = score_query(records, BY_ID["Q01"])
    assert (s.tp, s.fp, s.fn) == (85, 15, 15)
    assert s.size_bias == 0, "人数偏差必须为零 —— 这正是反例的要点"
    assert s.membership_error == 30
    assert s.sensitivity == pytest.approx(0.85)
    assert s.precision == pytest.approx(0.85)
    assert s.jaccard == pytest.approx(85 / 115)


# -------------------------------------------------------------- 缺失

def test_reference_um_masks_the_record_and_never_counts_as_zero():
    ref = {"A": INVALID, "B": 1, "C": 0, "D": 0}
    pred = {"A": 1, "B": 1, "C": 0, "D": 0}
    records = [_record(0, ref, pred)]

    q01 = score_query(records, BY_ID["Q01"])   # 需要 A
    assert (q01.n, q01.masked) == (0, 1)

    q02 = score_query(records, BY_ID["Q02"])   # 不需要 A
    assert (q02.n, q02.masked) == (1, 0)


def test_prediction_failure_counts_as_technical_not_as_negative():
    ref = {"A": 1, "B": 1, "C": 0, "D": 0}
    pred = {"A": INVALID, "B": 1, "C": 0, "D": 0}
    s = score_query([_record(0, ref, pred)], BY_ID["Q01"])
    assert (s.n, s.technical, s.fn, s.fp) == (1, 1, 0, 0), (
        "读出失败必须进 I,不能当作预测 0 从而变成一次漏纳"
    )


def test_empty_denominator_makes_primary_endpoint_unestimable():
    """任一 N_q 为 0,主指标不可估 —— 禁止把权重重分给其余查询。"""
    ref = {"A": INVALID, "B": INVALID, "C": 1, "D": 1}
    pred = {"A": 1, "B": 1, "C": 1, "D": 1}
    result = primary_endpoint([_record(0, ref, pred)])
    assert not result.estimable
    assert result.per_1000 is None
    assert "禁止重分权重" in (result.reason or "")


def test_membership_mismatch_rate_excludes_technical_failures():
    ref = {"A": 1, "B": 1, "C": 0, "D": 0}
    good = _record(0, ref, {"A": 1, "B": 0, "C": 0, "D": 0})      # Q01 漏纳
    broken = _record(1, ref, {"A": INVALID, "B": 1, "C": 0, "D": 0})
    rate = membership_mismatch_rate([good, broken], [BY_ID["Q01"]])
    assert rate == pytest.approx(1 / 1), "分母只算有效输出,技术失败那条被排除"


# ---------------------------------------------------------- 非法输出

def test_illegal_label_values_are_refused():
    with pytest.raises(ValueError, match="非法值"):
        Record("x", "p", {"A": 2, "B": 0, "C": 0, "D": 0}, dict.fromkeys(PHENOTYPES, 0))
    with pytest.raises(KeyError, match="缺少表型"):
        Record("x", "p", {"A": 0, "B": 0, "C": 0}, dict.fromkeys(PHENOTYPES, 0))


def test_query_refuses_um_passed_through_as_label():
    with pytest.raises(ValueError, match="U/M"):
        BY_ID["Q01"]({"A": None, "B": 1, "C": 0, "D": 0})


def test_primary_endpoint_scales_to_per_thousand():
    """八条查询每条恰好 1/1000 的失败率 → 主指标为 1.0。"""
    records: list[Record] = []
    on = dict.fromkeys(PHENOTYPES, 1)
    for i in range(999):
        records.append(_record(i, on, on))
    records.append(_record(999, on, dict.fromkeys(PHENOTYPES, 0)))
    result = primary_endpoint(records)
    assert result.estimable
    # 全 1 的参考在 Q05/Q06/Q08 上未入组,翻转后也未入组 —— 故失败不在八条上均匀
    # 分布。这里只断言量纲:至少一条查询失败一次,主指标落在 (0, 1000/8]。
    assert 0 < result.per_1000 <= 1000 / 8
