"""Independent scorer: no agent code, no model requests.

The denominator is fixed first: S comes from the task list, not from the rows received.
K = |S|, N = keys with a 0/1 reference, A = those with a binary prediction.

Two views of every F1, so a model cannot look better by failing on hard cases:

    answered   FAIL is left out of the confusion table (F1 over answered tasks only)
    all tasks  FAIL counts as an error: a FAIL on a positive is a false negative,
               a FAIL on a negative is a false positive

Accuracy over all tasks is correct / N, which counts FAIL as wrong.

    load_predictions -> join -> score / paired / bootstrap
"""

import csv

import numpy as np

from ..core import FINAL_STATES, PHENOTYPES, fail

PREDICTION_FIELDS = ("run_id", "split", "doc_key", "phenotype", "final_state",
                     "note_sha256")


def ratio(num, den):
    return None if not den else num / den


# ------------------------------------------------------------ loading

def load_predictions(path, tasks, *, split=None):
    """Read predictions.csv and check every key and note hash against the task list.

    Exactly six columns, unique keys, key set equal to S (no intersection), matching hashes.
    """
    with open(path, newline="", encoding="utf-8") as fh:
        reader = csv.DictReader(fh)
        if tuple(reader.fieldnames or ()) != PREDICTION_FIELDS:
            fail(f"{path}: columns must be {PREDICTION_FIELDS}, got {reader.fieldnames}")
        rows = list(reader)
    expected = {(t["doc_key"], t["phenotype"]): t["note_sha256"] for t in tasks}
    out, runs = {}, set()
    for row in rows:
        key = (row["doc_key"], row["phenotype"])
        if key in out:
            fail(f"duplicate prediction key {key}")
        if key not in expected:
            fail(f"prediction key outside the task list: {key}")
        if row["note_sha256"] != expected[key]:
            fail(f"{key}: note hash does not match the task list")
        if row["final_state"] not in FINAL_STATES:
            fail(f"{key}: invalid final state {row['final_state']!r}")
        if split and row["split"] != split:
            fail(f"{key}: split is {row['split']!r}, expected {split!r}")
        out[key] = row["final_state"]
        runs.add(row["run_id"])
    missing = sorted(set(expected) - set(out))
    if missing:
        fail(f"predictions are missing {len(missing)} keys; no intersection is taken")
    if len(runs) != 1:
        fail(f"one predictions file must have one run_id, got {sorted(runs)}")
    return out


def join(keys, predictions, reference, patient_of):
    """-> [{doc_key, phenotype, patient, gold, pred}], sorted by key.

    `reference` covers every key (explicit None allowed); `patient_of` covers every note.
    """
    rows = []
    for key in sorted(keys):
        if key not in reference:
            fail(f"reference lacks key {key}")
        if key[0] not in patient_of:
            fail(f"{key[0]} has no patient mapping")
        gold = reference[key]
        if gold not in (0, 1, None) or isinstance(gold, bool):
            fail(f"{key}: invalid reference value {gold!r}")
        rows.append({"doc_key": key[0], "phenotype": key[1],
                     "patient": patient_of[key[0]], "gold": gold,
                     "pred": predictions[key]})
    return rows


# ------------------------------------------------------------ single-run metrics

def f1_of(tp, fp, fn):
    """Undefined (None) when neither reference nor prediction has a positive."""
    den = 2 * tp + fp + fn
    return (None, "no_positives") if den == 0 else (2 * tp / den, None)


def _cell(pred, gold, fail_as_error):
    """Index into [tp, fp, tn, fn], or None when the task is left out."""
    if gold is None:
        return None
    if pred == "FAIL":
        return (3 if gold else 1) if fail_as_error else None
    p = int(pred)
    return 0 if p and gold else 1 if p else 3 if gold else 2


def confusion(rows, pred="pred", *, fail_as_error=False):
    """-> {phenotype: [tp, fp, tn, fn]} over keys with a valid reference."""
    out = {}
    for r in rows:
        cell = out.setdefault(r["phenotype"], [0, 0, 0, 0])
        i = _cell(r[pred], r["gold"], fail_as_error)
        if i is not None:
            cell[i] += 1
    return out


def macro(conf, scope):
    """Unweighted mean of the 16 F1s; None if any is undefined, listing the undefined ones."""
    f1s = {p: f1_of(conf[p][0], conf[p][1], conf[p][3])[0] for p in scope}
    undefined = sorted(p for p, v in f1s.items() if v is None)
    defined = [v for v in f1s.values() if v is not None]
    return {"macro_f1": None if undefined else sum(defined) / len(scope),
            "macro_f1_estimable_only": ratio(sum(defined), len(defined)),
            "undefined": undefined}


def score(rows, scope=PHENOTYPES, pred="pred"):
    conf = confusion(rows, pred)
    conf_all = confusion(rows, pred, fail_as_error=True)
    for p in scope:
        conf.setdefault(p, [0, 0, 0, 0])
        conf_all.setdefault(p, [0, 0, 0, 0])
    k = len(rows)
    valid = [r for r in rows if r["gold"] is not None]
    n = len(valid)
    a = sum(r[pred] != "FAIL" for r in valid)
    fails = sum(r[pred] == "FAIL" for r in rows)
    correct = sum(r[pred] != "FAIL" and int(r[pred]) == r["gold"] for r in valid)

    by_doc = {}
    for r in rows:
        by_doc.setdefault(r["doc_key"], []).append(r[pred] != "FAIL")

    per = {}
    for p in scope:
        tp, fp, tn, fn = conf[p]
        f1, why = f1_of(tp, fp, fn)
        pos = [r for r in rows if r["phenotype"] == p and r["gold"] == 1]
        per[p] = {"tp": tp, "fp": fp, "tn": tn, "fn": fn,
                  "precision": ratio(tp, tp + fp), "recall": ratio(tp, tp + fn),
                  "f1": f1, "f1_undefined": why,
                  "f1_all_tasks": f1_of(conf_all[p][0], conf_all[p][1], conf_all[p][3])[0],
                  "fail": sum(r["phenotype"] == p and r[pred] == "FAIL" for r in rows),
                  "positive_notes": len(pos),
                  "positive_patients": len({r["patient"] for r in pos})}
    tp, fp, tn, fn = (sum(c[i] for c in conf.values()) for i in range(4))
    atp, afp, _, afn = (sum(c[i] for c in conf_all.values()) for i in range(4))
    macro_all = macro(conf_all, scope)
    complete = a == n
    return {"k": k, "n": n, "a": a, "fail": fails, "correct": correct,
            "complete": complete,
            "fail_rate": ratio(fails, k), "fill_rate": ratio(k - fails, k),
            "complete_note_rate": ratio(sum(all(v) for v in by_doc.values()), len(by_doc)),
            "accuracy": ratio(correct, n) if complete else None,
            "correct_over_n": ratio(correct, n), "correct_over_a": ratio(correct, a),
            "error_rate_answered": ratio(a - correct, a),
            "micro_f1": f1_of(tp, fp, fn)[0],
            "micro_f1_all_tasks": f1_of(atp, afp, afn)[0],
            "macro_f1_all_tasks": macro_all["macro_f1"],
            "macro_f1_all_tasks_estimable_only": macro_all["macro_f1_estimable_only"],
            "micro_precision": ratio(tp, tp + fp), "micro_recall": ratio(tp, tp + fn),
            **macro(conf, scope), "by_phenotype": per}


# ------------------------------------------------------------ paired comparison

def _status(pred, gold):
    if pred == "FAIL":
        return "fail"
    return "right" if int(pred) == gold else "wrong"


def paired(rows, scope=PHENOTYPES, base="baseline", cand="candidate"):
    """Same-key pairing: correction = wrong->right, regression = right->wrong; FAIL moves apart."""
    sb, sc = score(rows, scope, base), score(rows, scope, cand)
    transitions = {}
    for r in rows:
        if r["gold"] is None:
            continue
        move = f"{_status(r[base], r['gold'])}->{_status(r[cand], r['gold'])}"
        transitions[move] = transitions.get(move, 0) + 1
    corrections = transitions.get("wrong->right", 0)
    regressions = transitions.get("right->wrong", 0)
    net = corrections - regressions
    # every move into or out of "right", FAIL moves included, must add up to the change
    # in correct count; net_corrections alone covers only wrong <-> right
    gained = sum(v for m, v in transitions.items() if m.endswith("->right") and m != "right->right")
    lost = sum(v for m, v in transitions.items() if m.startswith("right->") and m != "right->right")
    if gained - lost != sc["correct"] - sb["correct"]:
        fail("transitions disagree with the change in correct count; pairing is wrong")

    def delta(x, y):
        return None if x is None or y is None else 100 * (y - x)

    return {"baseline": sb, "candidate": sc,
            "corrections": corrections, "regressions": regressions,
            "net_corrections": net, "transitions": transitions,
            "delta_correct": sc["correct"] - sb["correct"],
            "delta_macro_f1_pp": delta(sb["macro_f1"], sc["macro_f1"]),
            "delta_macro_f1_all_tasks_pp": delta(sb["macro_f1_all_tasks"],
                                                 sc["macro_f1_all_tasks"]),
            "delta_accuracy_pp": delta(sb["accuracy"], sc["accuracy"]),
            "delta_micro_f1_pp": delta(sb["micro_f1"], sc["micro_f1"])}


def join_pair(keys, base_preds, cand_preds, reference, patient_of):
    rows = join(keys, base_preds, reference, patient_of)
    for r in rows:
        r["baseline"] = r.pop("pred")
        r["candidate"] = cand_preds[(r["doc_key"], r["phenotype"])]
    return rows


# ------------------------------------------------------------ patient-level bootstrap

def _cells(rows, scope, pred, fail_as_error):
    """patient -> phenotype -> [tp, fp, tn, fn]."""
    index = {p: i for i, p in enumerate(scope)}
    out = {}
    for r in rows:
        cells = out.setdefault(r["patient"], [[0, 0, 0, 0] for _ in scope])
        i = _cell(r[pred], r["gold"], fail_as_error)
        if i is not None:
            cells[index[r["phenotype"]]][i] += 1
    return out


def weighted(cells_by_patient, weights, scope):
    """Merge confusion tables by resampled patient weights; a patient drawn twice counts twice."""
    total = [[0, 0, 0, 0] for _ in scope]
    for patient, w in weights.items():
        for i, cell in enumerate(cells_by_patient[patient]):
            for j in range(4):
                total[i][j] += w * cell[j]
    return total


def _macro_batch(totals):
    """totals: [draws, phenotypes, 4] -> Macro-F1 per draw; NaN if any phenotype is undefined."""
    tp, fp, fn = totals[..., 0], totals[..., 1], totals[..., 3]
    den = 2 * tp + fp + fn
    with np.errstate(invalid="ignore", divide="ignore"):
        f1 = np.where(den > 0, 2 * tp / np.where(den > 0, den, 1), np.nan)
    return f1.mean(axis=1)


def bootstrap(rows, scope=PHENOTYPES, *, draws=10_000, seed=20261219,
              base="baseline", cand="candidate", chunk=500, fail_as_error=False):
    """Paired patient-level bootstrap of the Macro-F1 difference, in percentage points.

    Both runs share each draw's weights. Undefined draws are counted, not redrawn or
    zero-filled; the interval is marked conditional when any occur.
    """
    cb = _cells(rows, scope, base, fail_as_error)
    cc = _cells(rows, scope, cand, fail_as_error)
    patients = sorted(cb)
    arr_b = np.array([cb[p] for p in patients], dtype=np.int64)   # [P, 16, 4]
    arr_c = np.array([cc[p] for p in patients], dtype=np.int64)
    flat_b, flat_c = arr_b.reshape(len(patients), -1), arr_c.reshape(len(patients), -1)
    rng = np.random.default_rng(seed)
    deltas = []
    done = 0
    while done < draws:
        size = min(chunk, draws - done)
        picks = rng.integers(0, len(patients), size=(size, len(patients)))
        weights = np.zeros((size, len(patients)), dtype=np.int64)
        np.add.at(weights, (np.arange(size)[:, None], picks), 1)
        mb = _macro_batch((weights @ flat_b).reshape(size, len(scope), 4))
        mc = _macro_batch((weights @ flat_c).reshape(size, len(scope), 4))
        deltas.append(100 * (mc - mb))
        done += size
    deltas = np.concatenate(deltas)
    ok = deltas[~np.isnan(deltas)]
    unestimable = int(draws - ok.size)
    ci = ([float(np.percentile(ok, 2.5)), float(np.percentile(ok, 97.5))]
          if ok.size else [None, None])
    return {"draws": draws, "seed": seed, "method": "percentile (numpy linear)",
            "fail_as_error": fail_as_error,
            "estimable": int(ok.size), "unestimable": unestimable,
            "conditional": unestimable > 0, "ci95_pp": ci}
