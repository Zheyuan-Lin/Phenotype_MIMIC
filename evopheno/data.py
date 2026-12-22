"""Controlled-area access: roster, notes and the sealed reference -> task list.

Layout (built by scripts/prepare_dataset.py):

    controlled/split.csv      patient_key, doc_key, split
    derived/note_index.csv    ..., dup_group, status
    raw/MANIFEST.csv          doc_key, sha256, ...
    raw/notes/<doc_key>.txt
    sealed/reference.csv      doc_key, phenotype, reference, valid

The prediction side reads tasks and notes only. `sealed/` is kept at 000; prediction
refuses to start while it is readable, and the scorer opens it only inside `unsealed()`.
"""

import contextlib
import csv
import hashlib
import os
import pathlib
import sys

from .core import PHENOTYPES, SPLITS, fail

csv.field_size_limit(sys.maxsize)

TASK_FIELDS = ("doc_key", "phenotype", "note_sha256")
SEALED = "sealed"

# Run outputs contain note text; the repo has a public remote, so they never go here.
REPO = pathlib.Path(__file__).resolve().parents[1]


def guard_output(path):
    """Create an owner-only output directory outside the repo."""
    path = pathlib.Path(path).expanduser().resolve()
    if path == REPO or REPO in path.parents:
        fail(f"output directory {path} is inside the repo; outputs contain note text")
    path.mkdir(parents=True, exist_ok=True)
    path.chmod(0o700)
    return path


@contextlib.contextmanager
def private_files():
    """Files created inside this block are owner-only."""
    old = os.umask(0o077)
    try:
        yield
    finally:
        os.umask(old)


def check_sealed(base):
    """Prediction must not start while the reference is readable.

    Same-account permissions are a mechanical gate, not isolation: they turn
    "prediction ran with the reference readable" into an explicit refusal.
    """
    sealed = pathlib.Path(base) / SEALED
    if sealed.exists() and os.access(sealed, os.R_OK | os.X_OK):
        fail(f"{sealed} is readable; run chmod 000 {sealed} before predicting")
    return True


def seal(base):
    sealed = pathlib.Path(base) / SEALED
    if sealed.exists():
        sealed.chmod(0o000)


@contextlib.contextmanager
def unsealed(base):
    """Open the reference briefly; it is re-sealed even if the block fails."""
    sealed = pathlib.Path(base) / SEALED
    sealed.chmod(0o500)
    try:
        yield sealed
    finally:
        sealed.chmod(0o000)


# EVOPHENO_DATA_ROOT names the controlled area. E01_DATA_ROOT is read only as a fallback
# so cluster env.sh files written before the rename keep working.
ROOT_VARS = ("EVOPHENO_DATA_ROOT", "E01_DATA_ROOT")


def root(*, must_exist=True):
    raw = next((os.environ[v] for v in ROOT_VARS if os.environ.get(v)), None)
    if not raw:
        fail("EVOPHENO_DATA_ROOT is not set")
    path = pathlib.Path(raw).expanduser()
    if not path.is_absolute():
        fail(f"EVOPHENO_DATA_ROOT must be an absolute path, got {raw!r}")
    if must_exist and not path.is_dir():
        fail(f"{path} does not exist")
    return path


def _rows(path):
    with open(path, newline="", encoding="utf-8") as fh:
        return list(csv.DictReader(fh))


def sha256(raw):
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def check_partition(split_rows, index_rows=()):
    """One owner per note, all of a patient's notes in one split, no cluster across splits.

    Returns doc_key -> (patient_key, split).
    """
    owner, problems = {}, []
    for row in split_rows:
        doc, patient, split = row["doc_key"], row["patient_key"], row["split"]
        if split not in SPLITS:
            problems.append(f"{doc}: unknown split {split!r}")
        if doc in owner and owner[doc] != (patient, split):
            problems.append(f"{doc}: linked to both {owner[doc]} and {(patient, split)}")
        owner[doc] = (patient, split)

    splits_of = {}
    for patient, split in owner.values():
        splits_of.setdefault(patient, set()).add(split)
    problems += [f"patient {p} spans splits {sorted(s)}"
                 for p, s in splits_of.items() if len(s) > 1]

    clusters = {}
    for row in index_rows:
        if row.get("dup_group") and row["doc_key"] in owner:
            clusters.setdefault(row["dup_group"], set()).add(owner[row["doc_key"]][1])
        if row.get("status") not in (None, "", "included"):
            problems.append(f"{row['doc_key']}: status {row['status']!r} is not included")
    problems += [f"duplicate cluster {g} spans splits {sorted(s)}"
                 for g, s in clusters.items() if len(s) > 1]

    if problems:
        fail(f"partition check failed ({len(problems)}): " + "; ".join(sorted(problems)[:10]))
    return owner


def roster(base, split, *, patients=None):
    """[(doc_key, patient_key)] for a split, sorted by patient key.

    `patients=N` keeps every admission of the first N patients by key (a pilot).
    """
    index = base / "derived" / "note_index.csv"
    owner = check_partition(_rows(base / "controlled" / "split.csv"),
                            _rows(index) if index.exists() else ())
    docs = sorted((d, p) for d, (p, s) in owner.items() if s == split)
    if not docs:
        fail(f"split {split} has no notes")
    if patients is not None:
        keep = sorted({p for _, p in docs})[:patients]
        docs = [(d, p) for d, p in docs if p in keep]
    return docs


def note_hashes(base, doc_keys):
    wanted = set(doc_keys)
    out = {r["doc_key"]: r["sha256"] for r in _rows(base / "raw" / "MANIFEST.csv")
           if r["doc_key"] in wanted}
    missing = sorted(wanted - set(out))
    if missing:
        fail(f"MANIFEST.csv lacks {len(missing)} note hashes")
    return out


def read_note(base, doc_key, expected_sha256):
    raw = (base / "raw" / "notes" / f"{doc_key}.txt").read_text(encoding="utf-8")
    if not raw.strip():
        fail(f"{doc_key}: empty note")
    if sha256(raw) != expected_sha256:
        fail(f"{doc_key}: note hash does not match the manifest")
    return raw


def expand(hashes, scope=PHENOTYPES):
    """Notes x phenotypes, sorted by key."""
    return [{"doc_key": d, "phenotype": p, "note_sha256": hashes[d]}
            for d in sorted(hashes) for p in scope]


def write_tasks(path, tasks):
    with open(path, "w", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=TASK_FIELDS)
        writer.writeheader()
        writer.writerows(tasks)


def read_tasks(path):
    rows = _rows(path)
    if not rows or tuple(rows[0]) != TASK_FIELDS:
        fail(f"{path}: columns must be {TASK_FIELDS}")
    keys = [(r["doc_key"], r["phenotype"]) for r in rows]
    if len(keys) != len(set(keys)):
        fail(f"{path}: duplicate task keys")
    bad = sorted({p for _, p in keys} - set(PHENOTYPES))
    if bad:
        fail(f"{path}: unknown phenotypes {bad}")
    return rows


# Scorer only below this line.

def reference(base, keys):
    """Sealed reference -> {(doc_key, phenotype): 0 | 1 | None}.

    `valid=0` is an explicit missing value and is allowed; a missing row is not.
    """
    wanted = set(keys)
    out = {}
    with unsealed(base) as sealed:
        rows = _rows(sealed / "reference.csv")
    for row in rows:
        key = (row["doc_key"], row["phenotype"])
        if key not in wanted:
            continue
        if key in out:
            fail(f"reference has a duplicate row for {key}")
        if row["valid"] == "1":
            if row["reference"] not in ("0", "1"):
                fail(f"{key}: invalid reference value {row['reference']!r}")
            out[key] = int(row["reference"])
        else:
            out[key] = None
    missing = sorted(wanted - set(out))
    if missing:
        fail(f"reference is missing {len(missing)} rows; only explicit missing values "
             "are allowed")
    return out


def scoring_inputs(base, tasks, split):
    """Rebuild the task list from the roster, check the split, and load patients and reference.

    A subset (a pilot) must hold every note of each patient it includes, so patient-level
    resampling stays valid. Returns (keys, reference, patient_of, scope).
    """
    docs = sorted({t["doc_key"] for t in tasks})
    if expand(note_hashes(base, docs)) != [dict(t) for t in tasks]:
        fail("tasks.csv does not match the list rebuilt from the roster")
    owner = check_partition(_rows(base / "controlled" / "split.csv"))
    if any(owner[d][1] != split for d in docs):
        fail(f"task list contains notes outside {split}")
    patients = {owner[d][0] for d in docs}
    split_docs = {d for d, (_, s) in owner.items() if s == split}
    partial = sorted({owner[d][0] for d in split_docs - set(docs)} & patients)
    if partial:
        fail(f"{len(partial)} patients have only some of their notes in the task list")
    scope = {"split": split, "notes": len(docs), "split_notes": len(split_docs),
             "patients": len(patients), "full_split": set(docs) == split_docs}
    keys = [(t["doc_key"], t["phenotype"]) for t in tasks]
    return keys, reference(base, keys), {d: owner[d][0] for d in docs}, scope
