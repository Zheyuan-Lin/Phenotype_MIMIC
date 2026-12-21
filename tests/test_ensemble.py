"""Offline ensembles: majority vote (with FAIL and ties), complementarity, oracle; hand-worked."""

import pytest

from evopheno import DataError
from evopheno.scoring import ensemble

K = [("d1", "p"), ("d2", "p"), ("d3", "p"), ("d4", "p"), ("d5", "p")]


def preds(*states):
    return dict(zip(K, states))


def test_majority_is_strict_over_all_voters_and_fail_abstains():
    a = preds("1", "1", "0", "1", "FAIL")
    b = preds("1", "0", "0", "FAIL", "FAIL")
    c = preds("0", "1", "1", "0", "1")
    assert ensemble.majority({"a": a, "b": b, "c": c}) == preds("1", "1", "0", "FAIL", "FAIL")
    # a two-voter tie is FAIL
    assert ensemble.majority({"a": a, "c": c})[K[0]] == "FAIL"


def test_complementarity_hand_worked():
    gold = dict(zip(K, (1, 0, 1, 0, None)))
    a = preds("1", "1", "0", "FAIL", "1")        # right wrong wrong wrong (no reference)
    b = preds("0", "0", "1", "0", "0")           # wrong right right right
    out = ensemble.complementarity(a, b, gold)
    assert out["tasks"] == 4
    assert (out["a_wrong"], out["b_right_when_a_wrong"]) == (3, 3)
    assert (out["a_right"], out["b_wrong_when_a_right"]) == (1, 1)
    assert out["both_wrong"] == 0
    assert out["p_b_right_given_a_wrong"] == 1.0 and out["p_b_wrong_given_a_right"] == 1.0
    assert out["selection_score"] == 0.0
    assert out["disagreement_rate"] == 1.0


def test_oracle_counts_any_right_and_is_marked_analysis_only():
    gold = dict(zip(K, (1, 0, 1, 0, 1)))
    out = ensemble.oracle({"a": preds("1", "1", "0", "FAIL", "0"),
                           "b": preds("0", "1", "1", "1", "0")}, gold)
    assert (out["any_right"], out["all_wrong"]) == (2, 3)          # d1、d3
    assert out["analysis_only"] is True


def test_different_task_sets_are_refused():
    with pytest.raises(DataError, match="task keys"):
        ensemble.majority({"a": preds("1", "1", "1", "1", "1"), "b": {K[0]: "1"}})
