"""Dataset checks: partitions, task keys and the reference."""

import csv

import pytest

from conftest import write_root
from evopheno import DataError, data
from evopheno.core import PHENOTYPES
from evopheno.runner import PREDICTION_FIELDS
from evopheno.scoring import load_predictions

DOCS = [("d1", "p1", "build"), ("d2", "p1", "build"), ("d3", "p2", "val")]


def test_clean_partition_passes(tmp_path):
    base = write_root(tmp_path, DOCS)
    assert data.roster(base, "build") == [("d1", "p1"), ("d2", "p1")]


@pytest.mark.parametrize("docs,index,needle", [
    ([("d1", "p1", "build"), ("d2", "p1", "val")], (), "spans splits"),
    ([("d1", "p1", "build"), ("d1", "p2", "build")], (), "linked to both"),
    (DOCS, [{"doc_key": "d1", "dup_group": "g", "status": "included"},
            {"doc_key": "d3", "dup_group": "g", "status": "included"}], "duplicate cluster"),
    (DOCS, [{"doc_key": "d1", "dup_group": "", "status": "pending_review"}], "not included"),
])
def test_partition_conflicts_stop_before_running(tmp_path, docs, index, needle):
    base = write_root(tmp_path, docs, index=index)
    with pytest.raises(DataError, match=needle):
        data.roster(base, "build")


def test_patient_subset_keeps_all_admissions(tmp_path):
    base = write_root(tmp_path, DOCS + [("d4", "p0", "build")])
    assert data.roster(base, "build", patients=1) == [("d4", "p0")]
    assert {d for d, _ in data.roster(base, "build", patients=2)} == {"d1", "d2", "d4"}


def _tasks(base):
    docs = data.roster(base, "build")
    return data.expand(data.note_hashes(base, [d for d, _ in docs]))


def _write_preds(path, tasks, *, drop=(), extra=(), mutate=None, fields=PREDICTION_FIELDS):
    rows = [{"run_id": "R", "split": "build", "doc_key": t["doc_key"],
             "phenotype": t["phenotype"], "final_state": "0",
             "note_sha256": t["note_sha256"]} for t in tasks
            if (t["doc_key"], t["phenotype"]) not in drop]
    rows += list(extra)
    if mutate:
        mutate(rows)
    with open(path, "w", newline="") as fh:
        w = csv.DictWriter(fh, fieldnames=fields, extrasaction="ignore")
        w.writeheader()
        w.writerows(rows)
    return path


def test_independent_roster_rejects_bad_keys(tmp_path):
    base = write_root(tmp_path / "root", DOCS)
    tasks = _tasks(base)
    assert len(load_predictions(_write_preds(tmp_path / "ok.csv", tasks), tasks)) == 32

    # dropping a key from both predictions and tasks.csv is still caught by the roster
    dropped = ("d1", PHENOTYPES[0])
    shrunk = [t for t in tasks if (t["doc_key"], t["phenotype"]) != dropped]
    assert data.expand(data.note_hashes(base, ["d1", "d2"])) != shrunk
    with pytest.raises(DataError, match="missing"):
        load_predictions(_write_preds(tmp_path / "a.csv", tasks, drop={dropped}), tasks)

    dup = dict(run_id="R", split="build", doc_key="d1", phenotype=PHENOTYPES[0],
               final_state="1", note_sha256=tasks[0]["note_sha256"])
    with pytest.raises(DataError, match="duplicate"):
        load_predictions(_write_preds(tmp_path / "b.csv", tasks, extra=[dup]), tasks)
    foreign = dict(dup, doc_key="zz")
    with pytest.raises(DataError, match="outside the task list"):
        load_predictions(_write_preds(tmp_path / "c.csv", tasks, extra=[foreign]), tasks)

    def bad_hash(rows):
        rows[0]["note_sha256"] = "0" * 64
    with pytest.raises(DataError, match="hash"):
        load_predictions(_write_preds(tmp_path / "d.csv", tasks, mutate=bad_hash), tasks)


def test_reference_missing_vs_deleted(tmp_path):
    key = ("d1", "hfref")
    base = write_root(tmp_path, DOCS, reference={key: None})
    keys = [(t["doc_key"], t["phenotype"]) for t in _tasks(base)]
    ref = data.reference(base, keys)
    assert ref[key] is None and sum(v is not None for v in ref.values()) == len(keys) - 1

    with data.unsealed(base) as sealed:
        path = sealed / "reference.csv"
        rows = [r for r in csv.DictReader(open(path))
                if (r["doc_key"], r["phenotype"]) != key]
        path.chmod(0o600)
        with open(path, "w", newline="") as fh:
            w = csv.DictWriter(fh, fieldnames=["doc_key", "phenotype", "reference", "valid"])
            w.writeheader()
            w.writerows(rows)
        (sealed).chmod(0o700)
    with pytest.raises(DataError, match="missing"):
        data.reference(base, keys)


def test_note_hash_mismatch_blocks(tmp_path):
    base = write_root(tmp_path, DOCS)
    (base / "raw" / "notes" / "d1.txt").write_text("edited")
    with pytest.raises(DataError, match="hash"):
        data.read_note(base, "d1", data.note_hashes(base, ["d1"])["d1"])


def test_prediction_side_refuses_a_readable_reference(tmp_path):
    import os
    base = write_root(tmp_path, DOCS)
    with pytest.raises(DataError, match="readable"):
        data.check_sealed(base)
    data.seal(base)
    assert data.check_sealed(base)
    assert not os.access(base / "sealed", os.R_OK)


def test_scorer_unseals_briefly_and_reseals_even_on_error(tmp_path):
    import os
    base = write_root(tmp_path, DOCS)
    data.seal(base)
    keys = [(t["doc_key"], t["phenotype"]) for t in _tasks(base)]
    assert len(data.reference(base, keys)) == len(keys)
    assert not os.access(base / "sealed", os.R_OK)
    with pytest.raises(DataError):
        data.reference(base, keys + [("zz", "sle")])
    assert not os.access(base / "sealed", os.R_OK)
