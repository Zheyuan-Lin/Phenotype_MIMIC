"""M1-M5: scoring formulas, checked against hand-computed values."""

import csv
import json

import pytest

from conftest import write_root
from evopheno import DataError, data, scoring
from evopheno.core import PHENOTYPES
from evopheno.scoring.metrics import _cells, weighted

SCOPE = ("alpha", "beta")


def hand_rows():
    """The hand-worked example: two notes x two phenotypes."""
    ref = {"alpha": (1, 1), "beta": (1, 0)}
    b = {"alpha": ("1", "0"), "beta": ("1", "0")}
    e = {"alpha": ("1", "1"), "beta": ("0", "0")}
    return [{"doc_key": f"n{i}", "phenotype": p, "patient": f"p{i}", "gold": ref[p][i],
             "baseline": b[p][i], "candidate": e[p][i]}
            for p in SCOPE for i in range(2)]


def test_m1_hand_example():
    out = scoring.paired(hand_rows(), SCOPE)
    b, e = out["baseline"], out["candidate"]
    assert b["accuracy"] == e["accuracy"] == 3 / 4
    assert b["micro_f1"] == e["micro_f1"] == 4 / 5
    assert b["by_phenotype"]["alpha"]["f1"] == 2 / 3 and e["by_phenotype"]["alpha"]["f1"] == 1
    assert b["by_phenotype"]["beta"]["f1"] == 1 and e["by_phenotype"]["beta"]["f1"] == 0
    assert b["macro_f1"] == pytest.approx(5 / 6) and e["macro_f1"] == pytest.approx(1 / 2)
    assert out["delta_macro_f1_pp"] == pytest.approx(-100 / 3)
    assert (out["corrections"], out["regressions"], out["net_corrections"]) == (1, 1, 0)


def test_m1_reversed_and_self():
    rows = hand_rows()
    forward = scoring.paired(rows, SCOPE)
    backward = scoring.paired(rows, SCOPE, base="candidate", cand="baseline")
    assert backward["delta_macro_f1_pp"] == pytest.approx(-forward["delta_macro_f1_pp"])
    assert (backward["corrections"], backward["regressions"]) == (1, 1)
    same = scoring.paired(rows, SCOPE, base="baseline", cand="baseline")
    assert same["delta_macro_f1_pp"] == 0 and same["net_corrections"] == 0


def _one(gold, pred):
    return [{"doc_key": f"n{i}", "phenotype": "alpha", "patient": f"p{i}",
             "gold": g, "pred": p} for i, (g, p) in enumerate(zip(gold, pred))]


def test_m2_zero_denominators():
    all_neg = scoring.score(_one((0, 0), ("0", "0")), ("alpha",))
    assert all_neg["by_phenotype"]["alpha"]["f1"] is None
    assert all_neg["macro_f1"] is None and all_neg["undefined"] == ["alpha"]
    assert scoring.score(_one((0, 0), ("1", "0")), ("alpha",))["by_phenotype"]["alpha"]["f1"] == 0
    assert scoring.score(_one((1, 1), ("0", "0")), ("alpha",))["by_phenotype"]["alpha"]["f1"] == 0


def test_m3_fail_on_valid_and_missing_reference():
    rows = _one((1, 0, None), ("FAIL", "0", "0"))
    s = scoring.score(rows, ("alpha",))
    assert (s["k"], s["n"], s["a"], s["fail"]) == (3, 2, 1, 1)
    assert s["accuracy"] is None and not s["complete"]
    assert s["correct_over_n"] == 1 / 2 and s["correct_over_a"] == 1

    rows = _one((1, 0, None), ("1", "0", "FAIL"))
    s = scoring.score(rows, ("alpha",))
    assert (s["k"], s["n"], s["a"], s["fail"]) == (3, 2, 2, 1)
    assert s["complete"] and s["accuracy"] == 1 and s["fill_rate"] == 2 / 3


def test_m4_patient_weights_cover_all_admissions():
    rows = []
    for doc, patient in (("a1", "P"), ("a2", "P"), ("b1", "Q")):
        for p in PHENOTYPES:
            rows.append({"doc_key": doc, "phenotype": p, "patient": patient, "gold": 1,
                         "baseline": "1", "candidate": "0"})
    for side in ("baseline", "candidate"):
        total = weighted(_cells(rows, PHENOTYPES, side), {"P": 2}, PHENOTYPES)
        assert sum(sum(cell) for cell in total) == 64


def test_bootstrap_is_seeded_and_counts_unestimable():
    rows = hand_rows()
    a = scoring.bootstrap(rows, SCOPE, draws=200, seed=7)
    assert a == scoring.bootstrap(rows, SCOPE, draws=200, seed=7)
    assert a["estimable"] + a["unestimable"] == 200
    # two patients only: a draw of one patient twice may leave beta without positives (undefined, not redrawn)
    assert a["conditional"] == (a["unestimable"] > 0)


def test_m5_offline_recompute_from_frozen_files(tmp_path):
    docs = [("d1", "p1", "build"), ("d2", "p1", "build"), ("d3", "p2", "build")]
    ref = {("d1", "hfref"): 1, ("d2", "hfref"): None, ("d3", "sle"): 1}
    base = write_root(tmp_path / "root", docs, reference=ref)
    hashes = data.note_hashes(base, ["d1", "d2", "d3"])
    tasks = data.expand(hashes)
    preds = {(t["doc_key"], t["phenotype"]): "1" if t["phenotype"] == "hfref" else "0"
             for t in tasks}
    path = tmp_path / "predictions.csv"
    with open(path, "w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["run_id", "split", "doc_key", "phenotype", "final_state", "note_sha256"])
        for t in reversed(tasks):                      # row order does not matter (R3)
            w.writerow(["R", "build", t["doc_key"], t["phenotype"],
                        preds[(t["doc_key"], t["phenotype"])], t["note_sha256"]])
    keys = [(t["doc_key"], t["phenotype"]) for t in tasks]
    patient_of = {"d1": "p1", "d2": "p1", "d3": "p2"}

    in_memory = scoring.score(scoring.join(keys, preds, data.reference(base, keys), patient_of))
    loaded = scoring.load_predictions(path, tasks, split="build")
    from_disk = scoring.score(scoring.join(keys, loaded, data.reference(base, keys), patient_of))
    assert json.dumps(in_memory, sort_keys=True) == json.dumps(from_disk, sort_keys=True)
    assert from_disk["k"] == 48 and from_disk["n"] == 47
    hfref = from_disk["by_phenotype"]["hfref"]
    assert (hfref["tp"], hfref["fp"]) == (1, 1)                  # d2 has no reference and is not counted
    assert from_disk["by_phenotype"]["sle"]["fn"] == 1


def test_r3_scorer_rejects_gold_column_and_missing_columns(tmp_path):
    tasks = [{"doc_key": "d1", "phenotype": "sle", "note_sha256": "h"}]
    path = tmp_path / "p.csv"
    path.write_text("run_id,split,doc_key,phenotype,final_state,note_sha256,gold\n"
                    "R,build,d1,sle,1,h,1\n")
    with pytest.raises(DataError, match="columns"):
        scoring.load_predictions(path, tasks)
    path.write_text("run_id,split,doc_key,phenotype,final_state\nR,build,d1,sle,1\n")
    with pytest.raises(DataError, match="columns"):
        scoring.load_predictions(path, tasks)
    path.write_text("run_id,split,doc_key,phenotype,final_state,note_sha256\n"
                    "R,build,d1,sle,UNKNOWN,h\n")
    with pytest.raises(DataError, match="final state"):
        scoring.load_predictions(path, tasks)


def test_d6_test_split_publishes_no_per_example_feedback(tmp_path):
    with pytest.raises(DataError, match="Test"):
        scoring.write(tmp_path / "m.json", {}, split="test", rows=[])
    scoring.write(tmp_path / "m.json", {}, split="test")
    assert not list(tmp_path.glob("*feedback*"))
    scoring.write(tmp_path / "a.metrics.json", {}, split="build", rows=[])
    scoring.write(tmp_path / "b.metrics.json", {}, split="build", rows=[])
    assert {p.name for p in tmp_path.glob("*.feedback.jsonl")} == {"a.feedback.jsonl",
                                                                   "b.feedback.jsonl"}
