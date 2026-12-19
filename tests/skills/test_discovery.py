"""S8 的检索逻辑与 section 归属 —— 交付审查 2026-12-19。

这一组守的是一条边界:**模块里没有临床知识**。模型交什么词就搜什么词,Python
只铺正字法变体、抽数值、按版式分段 —— 所以这里的断言里不该出现"CHF 等于心衰"
这类映射,一旦出现就说明同义词表偷偷进来了。
"""

import pytest

from evopheno import DataError
from evopheno.skills import discovery, text

NOTE = ("Past Medical History: CHF, HTN\n"
        "DM2\n"
        "\n"
        "ECHOCARDIOGRAM REPORT\n"
        "LVEF 55% with mild diastolic dysfunction.\n"
        "Discharge Diagnosis:\n"
        "Heart failure with preserved ejection fraction.\n")


# ----------------------------------------------------------- 正字法变体

def test_separator_variants_cover_how_the_note_actually_spells_it():
    forms, truncated = discovery.variants("C. difficile")
    assert not truncated
    for spelling in ("C. difficile", "C.difficile", "C difficile",
                     "C-difficile", "Cdifficile"):
        assert spelling in forms


def test_acronyms_do_not_get_pluralised():
    """`LVEFs`、`LVEFes` 搜不到任何东西,只会让一次工具步多跑两趟。"""
    forms, _ = discovery.variants("LVEF")
    assert forms == ["LVEF"]


def test_latin_plural_is_covered():
    forms, _ = discovery.variants("metastasis")
    assert "metastases" in forms


def test_case_is_left_to_the_searcher():
    """大小写由 `text.search` 折叠。在这里再铺一遍只会让查询数翻倍。"""
    forms, _ = discovery.variants("Heart Failure")
    assert not any(f.islower() for f in forms)     # 一条小写变体都没铺
    assert text.search(NOTE, forms)                # 原文里却是小写的那一行


def test_variants_are_capped_and_say_so():
    long_term = " ".join(["alpha", "beta", "gamma", "delta"])
    forms, truncated = discovery.variants(long_term)
    assert len(forms) <= discovery.MAX_VARIANTS
    assert truncated is (len(forms) == discovery.MAX_VARIANTS)


def test_an_empty_concept_is_refused():
    with pytest.raises(DataError, match="不能为空白"):
        discovery.variants("   ")


# --------------------------------------------------------------- 数值

def test_numbers_keep_the_unit_and_refuse_to_name_the_metric():
    """**不猜指标名。** 先前取"最近的那个字母块",于是 `Last LVEF was 55%` 的
    指标被标成 `was`。左邻原样给出,哪个词是指标由模型判。
    """
    found = discovery.numbers("Last LVEF was 55%, BMI 31.2 kg/m2")
    assert [(n["value"], n["unit"]) for n in found] == [(55.0, "%"),
                                                        (31.2, "kg/m2")]
    assert "LVEF" in found[0]["before"]
    assert all("metric" not in n for n in found)


def test_a_non_unit_suffix_is_not_treated_as_a_unit():
    found = discovery.numbers("aged 55 years")
    assert found[0]["value"] == 55.0 and found[0]["unit"] == ""


# ------------------------------------------------------------- section

def test_sections_group_by_layout_not_by_meaning():
    where = text.sections(NOTE)
    assert where["L0001"] == "Past Medical History"
    assert where["L0005"] == "ECHOCARDIOGRAM REPORT"
    assert where["L0007"] == "Discharge Diagnosis"


def test_an_all_caps_abbreviation_in_the_body_is_not_a_section():
    """`DM2`、`HTN` 是正文里的缩写。缺这条时它们各自变成一个 section,
    于是整段病史挂到错误的出处名下(刚加完就在合成例上撞到了)。
    """
    where = text.sections(NOTE)
    assert where["L0002"] == "Past Medical History"


def test_lines_before_the_first_header_have_no_section():
    where = text.sections("Free text first.\nHISTORY OF PRESENT ILLNESS\nMore.\n")
    assert where["L0001"] == ""
    assert where["L0003"] == "HISTORY OF PRESENT ILLNESS"
