"""S10 criteria-v2: one I, L and T per card, each the whole card field."""

import copy

import pytest

from evopheno import DataError
from evopheno.core import PHENOTYPES
from evopheno.skills import criteria
from evopheno.skills.definitions import Library, make_card

T2D_RULE = ("The note identifies type 2 diabetes and documents treatment with an oral "
            "glucose-lowering drug, insulin, or both.")


def card(phenotype):
    return make_card(phenotype=phenotype, definition_text="synthetic question",
                     inclusion=T2D_RULE, exclusion="Insulin alone.",
                     time_window="Use this summary.", no_mention="NEG",
                     source="synthetic", revision="1")


def library():
    return Library([card(p) for p in PHENOTYPES])


def test_derive_gives_three_whole_fields_per_card_and_loads():
    blob = criteria.derive(library())
    loaded = criteria.load(blob, library())
    assert loaded["digest"] == criteria.digest(blob)
    items = loaded["phenotypes"]["diabetes_type_2"]["criteria"]
    assert [c["id"] for c in items] == ["diabetes_type_2.I", "diabetes_type_2.L",
                                        "diabetes_type_2.T"]
    # a composite rule, A and (B or C), stays one criterion
    assert items[0] == {"id": "diabetes_type_2.I", "kind": "positive_rule",
                        "text": T2D_RULE}
    assert sum(len(v["criteria"]) for v in loaded["phenotypes"].values()) == 48


def _tamper(fn):
    blob = criteria.derive(library())
    fn(blob["phenotypes"]["hfpef"]["criteria"])
    return blob


@pytest.mark.parametrize("mutate,needle", [
    (lambda c: c[0].update(text=c[0]["text"][:40]), "whole card field"),      # cut in half
    (lambda c: c[0].update(text=c[0]["text"] + " BMI > 30."), "whole card field"),
    (lambda c: c.pop(1), "exactly one"),                              # no L
    (lambda c: c.append(copy.deepcopy(c[0])), "exactly one"),         # two I
    (lambda c: c[1].update(kind="hard_exclusion"), "exactly one"),
    (lambda c: c[0].update(threshold={"op": ">", "value": 40}), "fields"),
    (lambda c: c[0].update(id="hfpef.I1"), "id"),
])
def test_any_reinterpretation_is_refused(mutate, needle):
    with pytest.raises(DataError, match=needle):
        criteria.load(_tamper(mutate), library())


def test_missing_phenotype_or_old_schema_is_refused():
    blob = criteria.derive(library())
    del blob["phenotypes"]["sle"]
    with pytest.raises(DataError, match="16"):
        criteria.load(blob, library())
    with pytest.raises(DataError, match="schema"):
        criteria.load({**criteria.derive(library()), "schema": "criteria-v1"}, library())
