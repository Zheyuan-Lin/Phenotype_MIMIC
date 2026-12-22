"""Independent check of the scorer on 20 synthetic cases.

`expected()` and `expected_pair()` below are a second, plain-Python implementation of the
metric definitions; they do not import evopheno.scoring. Each case compares them with the
production scorer. FAIL handling: "answered" metrics leave FAIL out, "all tasks" metrics
count a FAIL on a positive as a false negative and a FAIL on a negative as a false positive.
"""

import random

import pytest

from evopheno import DataError
from evopheno.scoring import metrics

SCOPE = ("a", "b")


# ------------------------------------------------------------ the second implementation

def _f1(tp, fp, fn):
    return None if 2 * tp + fp + fn == 0 else 2 * tp / (2 * tp + fp + fn)


def expected(rows, pred="pred"):
    valid = [r for r in rows if r["gold"] is not None]
    answered = [r for r in valid if r[pred] != "FAIL"]
    correct = [r for r in answered if int(r[pred]) == r["gold"]]
    out = {"k": len(rows), "n": len(valid), "a": len(answered), "correct": len(correct),
           "fail": sum(r[pred] == "FAIL" for r in rows)}
    for view in ("answered", "all"):
        counts = {}
        for p in SCOPE:
            tp = fp = fn = 0
            for r in valid:
                if r["phenotype"] != p:
                    continue
                if r[pred] == "FAIL":
                    if view == "all":
                        fn += r["gold"] == 1
                        fp += r["gold"] == 0
                    continue
                y = int(r[pred])
                tp += y == 1 and r["gold"] == 1
                fp += y == 1 and r["gold"] == 0
                fn += y == 0 and r["gold"] == 1
            counts[p] = (tp, fp, fn)
        f1s = [_f1(*counts[p]) for p in SCOPE]
        out[f"macro_{view}"] = None if None in f1s else sum(f1s) / len(f1s)
        out[f"micro_{view}"] = _f1(*(sum(c[i] for c in counts.values()) for i in range(3)))
        out[f"f1_{view}"] = dict(zip(SCOPE, f1s))
    out["accuracy"] = out["correct"] / out["n"] if out["a"] == out["n"] and out["n"] else None
    out["accuracy_all_tasks"] = out["correct"] / out["n"] if out["n"] else None
    return out


def expected_pair(rows):
    def status(p, g):
        return "fail" if p == "FAIL" else "right" if int(p) == g else "wrong"
    moves = {}
    for r in rows:
        if r["gold"] is not None:
            m = f"{status(r['baseline'], r['gold'])}->{status(r['candidate'], r['gold'])}"
            moves[m] = moves.get(m, 0) + 1
    return {"corrections": moves.get("wrong->right", 0),
            "regressions": moves.get("right->wrong", 0), "transitions": moves}


def produced(rows, pred="pred"):
    s = metrics.score(rows, SCOPE, pred)
    return {"k": s["k"], "n": s["n"], "a": s["a"], "correct": s["correct"], "fail": s["fail"],
            "macro_answered": s["macro_f1"], "micro_answered": s["micro_f1"],
            "macro_all": s["macro_f1_all_tasks"], "micro_all": s["micro_f1_all_tasks"],
            "f1_answered": {p: s["by_phenotype"][p]["f1"] for p in SCOPE},
            "f1_all": {p: s["by_phenotype"][p]["f1_all_tasks"] for p in SCOPE},
            "accuracy": s["accuracy"], "accuracy_all_tasks": s["correct_over_n"]}


def same(a, b):
    assert a.keys() == b.keys()
    for k in a:
        if isinstance(a[k], dict):
            same(a[k], b[k])
        elif a[k] is None or b[k] is None:
            assert a[k] is b[k] is None, k
        else:
            assert a[k] == pytest.approx(b[k]), k


def rows_of(golds, preds, patients=None):
    """golds/preds: per task, phenotypes alternate a, b; one note per two tasks."""
    out = []
    for i, (g, p) in enumerate(zip(golds, preds)):
        doc = f"d{i // 2}"
        out.append({"doc_key": doc, "phenotype": SCOPE[i % 2],
                    "patient": (patients or {}).get(doc, f"p{i // 2}"), "gold": g, "pred": p})
    return out


GOLD = [1, 0, 1, 1, 0, 0, 1, 0]
CASES = {
    "1 perfect": (GOLD, ["1", "0", "1", "1", "0", "0", "1", "0"]),
    "2 all wrong": (GOLD, ["0", "1", "0", "0", "1", "1", "0", "1"]),
    "3 all negative": (GOLD, ["0"] * 8),
    "4 all positive": (GOLD, ["1"] * 8),
    "5 mixed": (GOLD, ["1", "1", "0", "1", "0", "0", "1", "1"]),
    "6 all FAIL": (GOLD, ["FAIL"] * 8),
    "7 one missing reference": ([1, None, 1, 1, 0, 0, 1, 0], ["1", "1", "0", "1", "0", "0", "1", "0"]),
    "10 rare phenotype": ([0, 0, 0, 1, 0, 0, 0, 0], ["0", "0", "1", "1", "0", "0", "0", "0"]),
    "11 zero positive support": ([0, 1, 0, 0, 0, 1, 0, 0], ["0", "1", "0", "0", "0", "0", "0", "0"]),
}


@pytest.mark.parametrize("name", sorted(CASES))
def test_single_run_cases(name):
    golds, preds = CASES[name]
    rows = rows_of(golds, preds)
    same(expected(rows), produced(rows))


def test_6_all_fail_scores_zero_over_all_tasks_and_undefined_when_answered():
    rows = rows_of(*CASES["6 all FAIL"])
    s = metrics.score(rows, SCOPE)
    assert s["macro_f1"] is None and s["macro_f1_all_tasks"] == 0.0
    assert s["accuracy"] is None and s["correct_over_n"] == 0.0


def test_8_failing_hard_cases_cannot_raise_the_all_task_score():
    # B fails exactly where A was wrong: its answered F1 rises, its all-task F1 must not
    a = rows_of(GOLD, ["1", "1", "0", "1", "0", "0", "1", "1"])
    b = rows_of(GOLD, ["1", "FAIL", "FAIL", "1", "0", "0", "1", "FAIL"])
    sa, sb = metrics.score(a, SCOPE), metrics.score(b, SCOPE)
    assert sb["macro_f1"] > sa["macro_f1"]
    assert sb["macro_f1_all_tasks"] <= sa["macro_f1_all_tasks"]
    same(expected(b), produced(b))


def test_15_same_accuracy_different_f1():
    golds = [1, 0, 1, 0, 0, 0, 0, 0]
    x = rows_of(golds, ["1", "1", "0", "0", "0", "0", "0", "0"])
    y = rows_of(golds, ["0", "0", "1", "1", "0", "0", "0", "0"])
    assert expected(x)["correct"] == expected(y)["correct"]
    same(expected(x), produced(x))
    same(expected(y), produced(y))


def test_16_same_answered_f1_different_completeness():
    x = rows_of(GOLD, ["1", "0", "1", "1", "0", "0", "1", "0"])
    # the FAILs fall on one negative of each phenotype, so both answered F1s stay 1.0
    y = rows_of(GOLD, ["1", "FAIL", "1", "1", "FAIL", "0", "1", "0"])
    sx, sy = metrics.score(x, SCOPE), metrics.score(y, SCOPE)
    assert sx["macro_f1"] == sy["macro_f1"] == 1.0
    assert sy["macro_f1_all_tasks"] < 1.0 and not sy["complete"]
    same(expected(y), produced(y))


def pair(golds, base, cand):
    rows = rows_of(golds, base)
    for r, c in zip(rows, cand):
        r["baseline"] = r.pop("pred")
        r["candidate"] = c
    return rows


@pytest.mark.parametrize("base,cand", [
    (["1", "0", "1", "1", "0", "0", "1", "0"],) * 2,                       # 12 identical
    (["0", "1", "0", "0", "1", "1", "0", "1"], ["1", "0", "1", "1", "0", "0", "1", "0"]),  # 13
    (["1", "0", "1", "1", "0", "0", "1", "0"], ["0", "1", "0", "0", "1", "1", "0", "1"]),  # 14
    (["1", "FAIL", "0", "1", "0", "0", "1", "1"], ["FAIL", "0", "1", "FAIL", "1", "0", "1", "1"]),
])
def test_paired_transitions_match(base, cand):
    rows = pair(GOLD, base, cand)
    got = metrics.paired(rows, SCOPE)
    want = expected_pair(rows)
    assert {k: got[k] for k in want} == want
    assert got["delta_correct"] == (expected(rows, "candidate")["correct"]
                                    - expected(rows, "baseline")["correct"])


def test_12_identical_runs_have_a_zero_interval():
    rows = pair(GOLD, *(["1", "0", "1", "1", "0", "0", "1", "0"],) * 2)
    assert metrics.bootstrap(rows, SCOPE, draws=200)["ci95_pp"] == [0.0, 0.0]


def test_19_row_order_does_not_change_anything():
    rows = rows_of(*CASES["5 mixed"])
    shuffled = rows[:]
    random.Random(3).shuffle(shuffled)
    assert metrics.score(rows, SCOPE) == metrics.score(shuffled, SCOPE)


def test_9_20_patient_weights_keep_every_admission_and_multiplicity():
    # p0 has two notes; drawing p0 twice and p1 once must equal scoring the rows that way
    patients = {"d0": "p0", "d1": "p0", "d2": "p1", "d3": "p2"}
    rows = rows_of(GOLD, ["1", "1", "0", "1", "0", "0", "1", "1"], patients)
    weights = {"p0": 2, "p1": 1, "p2": 0}
    total = metrics.weighted(metrics._cells(rows, SCOPE, "pred", False), weights, SCOPE)
    resampled = [r for r in rows for _ in range(weights[r["patient"]])]
    for i, p in enumerate(SCOPE):
        want = expected(resampled)["f1_answered"][p]
        tp, fp, _, fn = total[i]
        assert _f1(tp, fp, fn) == pytest.approx(want)


def test_17_18_missing_and_duplicate_predictions_are_refused(tmp_path):
    tasks = [{"doc_key": "d0", "phenotype": p, "note_sha256": "h"} for p in SCOPE]
    header = "run_id,split,doc_key,phenotype,final_state,note_sha256\n"
    one = "R,build,d0,a,1,h\n"
    path = tmp_path / "p.csv"
    path.write_text(header + one)                                  # both runs missing d0/b
    with pytest.raises(DataError, match="missing"):
        metrics.load_predictions(path, tasks)
    path.write_text(header + one + one + "R,build,d0,b,0,h\n")
    with pytest.raises(DataError, match="duplicate"):
        metrics.load_predictions(path, tasks)
