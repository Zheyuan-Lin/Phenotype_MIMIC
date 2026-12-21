"""S8 search helpers and section grouping.

The module holds no clinical knowledge: no assertion here may map a term to a meaning
(e.g. CHF to heart failure); if one does, a synonym table has crept in.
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


def test_separator_variants_cover_how_the_note_actually_spells_it():
    forms, truncated = discovery.variants("C. difficile")
    assert not truncated
    for spelling in ("C. difficile", "C.difficile", "C difficile",
                     "C-difficile", "Cdifficile"):
        assert spelling in forms


def test_acronyms_do_not_get_pluralised():
    """Plurals of an acronym never match and only waste search passes."""
    forms, _ = discovery.variants("LVEF")
    assert forms == ["LVEF"]


def test_latin_plural_is_covered():
    forms, _ = discovery.variants("metastasis")
    assert "metastases" in forms


def test_case_is_left_to_the_searcher():
    """Case folding belongs to text.search; repeating it here only doubles the queries."""
    forms, _ = discovery.variants("Heart Failure")
    assert not any(f.islower() for f in forms)     # no lower-case variants
    assert text.search(NOTE, forms)                # yet the lower-case line is found


def test_variants_are_capped_and_say_so():
    long_term = " ".join(["alpha", "beta", "gamma", "delta"])
    forms, truncated = discovery.variants(long_term)
    assert len(forms) <= discovery.MAX_VARIANTS
    assert truncated is (len(forms) == discovery.MAX_VARIANTS)


def test_an_empty_concept_is_refused():
    with pytest.raises(DataError, match="must not be blank"):
        discovery.variants("   ")


def test_numbers_keep_the_unit_and_refuse_to_name_the_metric():
    """The text left of the number is returned as is; naming the metric is the model's job."""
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
    """DM2 and HTN are abbreviations in the body, not section headers."""
    where = text.sections(NOTE)
    assert where["L0002"] == "Past Medical History"


def test_lines_before_the_first_header_have_no_section():
    where = text.sections("Free text first.\nHISTORY OF PRESENT ILLNESS\nMore.\n")
    assert where["L0001"] == ""
    assert where["L0003"] == "HISTORY OF PRESENT ILLNESS"
