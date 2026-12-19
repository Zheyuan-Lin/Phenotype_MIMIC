"""S10 冻结条件集 —— 交付审查 2026-12-19。

两条不变量:条件**只能从卡来**(逐字子串),阈值**算得出才算**(单位不符就说
判不了)。前者是"不补充外部标准"的全部执行力,后者防的是一个看起来确定的错答案。
"""

import pytest

from evopheno import DataError
from evopheno.contract import PHENOTYPES
from evopheno.skills import criteria
from evopheno.skills.definitions import Library, make_card

HFPEF_INCLUSION = ("The note documents heart failure and a left ventricular "
                   "ejection fraction (LVEF) greater than 40%.")


def card(phenotype, **over):
    args = dict(phenotype=phenotype, definition_text="synthetic question",
                inclusion=HFPEF_INCLUSION, exclusion="An ejection fraction alone.",
                time_window="Use this summary.", no_mention="NEG",
                source="synthetic", revision="1")
    args.update(over)
    return make_card(**args)


def library():
    return Library([card(p) for p in PHENOTYPES])


def entry(phenotype, **over):
    """一个最小合法条目。id 带表型前缀 —— 条件 id **全局唯一**,16 份共用
    一个 `x.I1` 会在加载时撞上重复检查(写这组测试时先撞了一次)。
    """
    args = {"group": "ALL",
            "criteria": [{"id": f"{phenotype}.I1", "field": "inclusion",
                          "text": "documents heart failure"}]}
    args.update(over)
    return args


def blob(**per_phenotype):
    phenotypes = {p: entry(p) for p in PHENOTYPES}
    phenotypes.update(per_phenotype)
    return {"schema": criteria.SCHEMA, "phenotypes": phenotypes}


def test_loads_and_carries_its_own_digest():
    loaded = criteria.load(blob(), library())
    assert sorted(loaded["phenotypes"]) == sorted(PHENOTYPES)
    assert loaded["digest"] == criteria.digest(blob())


def test_a_criterion_not_quoted_from_the_card_is_rejected():
    """**这一条就是"不补充外部标准"。** 改一个字就不再是卡的子串。"""
    tampered = entry("hfpef", criteria=[
        {"id": "hfpef.I1", "field": "inclusion",
         "text": "documents congestive heart failure"}])
    with pytest.raises(DataError, match="不在卡的 inclusion 里逐字出现"):
        criteria.load(blob(hfpef=tampered), library())


def test_a_criterion_quoted_from_the_wrong_field_is_rejected():
    moved = entry("hfpef", criteria=[{"id": "hfpef.I1", "field": "exclusion",
                                      "text": "documents heart failure"}])
    with pytest.raises(DataError, match="不在卡的 exclusion 里逐字出现"):
        criteria.load(blob(hfpef=moved), library())


def test_every_phenotype_needs_criteria():
    """缺一张,那张卡上 S10 就静默失效 —— 而"没生效"读起来和"没用"一样。"""
    short = {p: entry(p) for p in PHENOTYPES if p != "sle"}
    with pytest.raises(DataError, match="条件集缺这些表型"):
        criteria.load({"schema": criteria.SCHEMA, "phenotypes": short}, library())


def test_exclusion_only_phenotype_is_rejected():
    only_exclusion = entry("sle", criteria=[
        {"id": "sle.E1", "field": "exclusion",
         "text": "An ejection fraction alone"}])
    with pytest.raises(DataError, match="一条纳入条件都没有"):
        criteria.load(blob(sle=only_exclusion), library())


def test_duplicate_criterion_ids_are_rejected():
    dup = entry("sle", criteria=[{"id": "same", "field": "inclusion",
                                  "text": "documents heart failure"}])
    with pytest.raises(DataError, match="条件 id 重复"):
        criteria.load(blob(sle=dup, hfpef=dup), library())


# ------------------------------------------------------------------ 阈值

def test_the_forty_percent_boundary_falls_on_the_operator():
    """`hfref` 的「Exactly 40% qualifies」与 `hfpef` 的「greater than 40%」
    在同一个数上必须给出相反答案 —— 这正是两张卡唯一的区别。
    """
    below = {"metric": "LVEF", "op": "<=", "value": 40, "unit": "%"}
    above = {"metric": "LVEF", "op": ">", "value": 40, "unit": "%"}
    assert criteria.compare(below, 40, "%")["satisfied"] is True
    assert criteria.compare(above, 40, "%")["satisfied"] is False
    assert criteria.compare(above, 40.1, "%")["satisfied"] is True


def test_mismatched_units_are_undetermined_not_false():
    """判不了要说判不了。硬比会给一个看起来确定的错答案。"""
    threshold = {"metric": "LVEF", "op": ">", "value": 40, "unit": "%"}
    out = criteria.compare(threshold, 31.2, "kg/m2")
    assert out["satisfied"] is None
    assert "unit_mismatch" in out["reason"]


def test_dimensionless_thresholds_accept_a_bare_number():
    """BMI 与"每周几杯"在卡上没有单位,正文里也没有 —— 两边都当无量纲。"""
    bmi = {"metric": "BMI", "op": ">", "value": 30, "unit": "none"}
    assert criteria.compare(bmi, 31.2, "")["satisfied"] is True
    assert criteria.compare(bmi, 30, "none")["satisfied"] is False


def test_no_threshold_and_non_numeric_are_undetermined():
    assert criteria.compare(None, 55, "%")["satisfied"] is None
    threshold = {"metric": "LVEF", "op": ">", "value": 40, "unit": "%"}
    assert criteria.compare(threshold, None, "%")["satisfied"] is None
    assert criteria.compare(threshold, True, "%")["satisfied"] is None
