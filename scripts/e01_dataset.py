"""E01 dataset: ingest MIMIC-IV notes -> clean -> deduplicate -> split -> verify -> publish.

    python3 scripts/e01_dataset.py build  <discharge.csv> <MIPA-datacard dir>
    python3 scripts/e01_dataset.py verify

Every check raises DataError (never assert, which python -O strips).

- The split is a pure function of (patient id, official split): adding or removing a
  patient never moves anyone else. split.csv is its output, kept for audit.
- note_id is <subject_id>-DS-<n>, so it identifies the patient; files, requests and logs
  use salted doc_keys, and the controlled ids stay in controlled/key_map.csv (0400).
- Everything is built and checked in .staging/ and swapped in only if it all passes.
"""

import collections
import csv
import hashlib
import itertools
import os
import pathlib
import re
import shutil
import sys
from datetime import datetime, timezone

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from evopheno.core import PHENOTYPES, DataError, fail             # noqa: E402

csv.field_size_limit(sys.maxsize)   # note text exceeds csv's default field limit

SEED = "E01-20261217"        # a new seed is a new split and voids every result
BUILD_SHARE = 0.70           # hash threshold for build within the development pool
TEXT_COLUMNS = ("text", "note_text", "TEXT")
OFFICIAL_SETS = frozenset({"test", "validation"})
LABEL_VALUES = frozenset({"0", "1", ""})
SHINGLE, JACCARD = 5, 0.90   # near-duplicate screen; flagged pairs go to manual review
SUBTREES = ("raw", "controlled", "derived", "sealed")

# Paths of earlier projects' artifacts; every number in this round must trace to this round.
LEGACY_PATTERNS = ("mipa-workspace", "legacy-copy", "/MIPA/", "_archive",
                   "wave1", "wave2", "pre_resplit", "gpt4o_predictions",
                   "train/indexes")


# ------------------------------------------------------------- controlled area and keys

def root():
    raw = os.environ.get("E01_DATA_ROOT")
    if not raw:
        fail("E01_DATA_ROOT is not set")
    path = pathlib.Path(raw).expanduser()
    if not path.is_absolute():
        fail(f"E01_DATA_ROOT must be absolute, got {raw!r}")
    return path


def salt():
    """The controlled-area salt ($ROOT/SALT). Never regenerated once products exist:
    a new salt would silently renumber every note."""
    f = root() / "SALT"
    if not f.exists():
        if any((root() / s).exists() for s in SUBTREES):
            fail(f"{f} is missing but products exist; recover the original salt")
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_bytes(os.urandom(32).hex().encode())
        f.chmod(0o400)
    return f.read_bytes().strip()


def key(value, purpose):
    """Controlled id -> opaque key; "doc" and "pat" keys are unrelated."""
    return hashlib.sha256(b"\x1f".join(
        (salt(), purpose.encode(), str(value).encode()))).hexdigest()[:16]


def note_path(doc_key, base=None):
    return (base or root()) / "raw" / "notes" / f"{doc_key}.txt"


def put(path, blob, mode=0o444):
    path.unlink(missing_ok=True)       # an existing 0444 file cannot be overwritten
    path.write_bytes(blob if isinstance(blob, bytes) else blob.encode("utf-8"))
    path.chmod(mode)


def put_csv(path, rows, fields, mode=0o444):
    path.unlink(missing_ok=True)
    with open(path, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields)
        w.writeheader()
        w.writerows(rows)
    path.chmod(mode)


def read_csv(path):
    with open(path, newline="") as f:
        return list(csv.DictReader(f))


# ------------------------------------------------------------- split and deduplication

def position(patient_id):
    """Patient id -> deterministic position in [0, 1)."""
    return int(hashlib.sha256(f"{SEED}:{patient_id}".encode())
               .hexdigest()[:16], 16) / 2**64


def assign(patient_id, official_set):
    """(patient id, official split) -> "build" | "val" | "test".

    Test is the official test half. The official "validation" half is our whole
    development pool, split into build/val by patient hash.
    """
    if official_set not in OFFICIAL_SETS:
        fail(f"invalid official split {official_set!r}; allowed {sorted(OFFICIAL_SETS)}")
    if official_set == "test":
        return "test"
    return "build" if position(patient_id) < BUILD_SHARE else "val"


def normalise(body):
    """Normalisation for duplicate screening only; never a model input."""
    body = re.sub(r"\[\*\*[^]]*\*\*\]", " ", body.lower())   # drop de-identification tags
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9 ]+", " ", body)).strip()


def shingles(clean):
    """Hashes of 5-word shingles. blake2b, not hash(), which is randomised per process."""
    words = clean.split()
    return {hashlib.blake2b(" ".join(words[i:i + SHINGLE]).encode(),
                            digest_size=8).digest()
            for i in range(max(len(words) - SHINGLE + 1, 1))}


def near_duplicates(sets):
    """Exact pairwise Jaccard with a lossless size pre-filter (J >= t implies size ratio >= t)."""
    order = sorted(sets, key=lambda k: (len(sets[k]), k))
    out = []
    for i, a in enumerate(order):
        na = len(sets[a])
        for b in order[i + 1:]:
            if na < JACCARD * len(sets[b]):
                break
            inter = len(sets[a] & sets[b])
            j = inter / (na + len(sets[b]) - inter or 1)
            if j >= JACCARD:
                out.append((a, b, round(j, 4)))
    return sorted(out)


def components(pairs, keys):
    """Duplicate pairs -> connected clusters (A~B and B~C put A, B, C together)."""
    parent = {k: k for k in keys}

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    for a, b, *_ in pairs:
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[ra] = rb
    groups = collections.defaultdict(list)
    for k in keys:
        groups[find(k)].append(k)
    return {r: sorted(ks) for r, ks in groups.items() if len(ks) > 1}


# ------------------------------------------------------------- inputs

def load_inputs(discharge, datacard):
    """Read labels and the official split with every uniqueness and consistency check.

    Duplicates are checked before building dicts, which would silently overwrite them.
    """
    for p in (discharge, datacard):
        hit = [s for s in LEGACY_PATTERNS if s in str(p)]
        if hit:
            fail(f"input path looks like an earlier project's artifact {hit}: {p}")

    label_rows = read_csv(f"{datacard}/data/annotations/labels.csv")
    dup = [k for k, n in collections.Counter(r["note_id"] for r in label_rows).items() if n > 1]
    if dup:
        fail(f"labels.csv has {len(dup)} duplicate note_ids")

    split_rows = read_csv(f"{datacard}/data/cohort/test_val/patient_grouped_split.csv")
    dup = [k for k, n in collections.Counter(r["hadm_id"] for r in split_rows).items() if n > 1]
    if dup:
        fail(f"the official split has {len(dup)} duplicate hadm_ids")

    bad = sorted({r["set"] for r in split_rows} - OFFICIAL_SETS)
    if bad:
        fail(f"the official split has invalid set values {bad}")

    labels = {r["note_id"]: r for r in label_rows}
    official = {r["hadm_id"]: r for r in split_rows}
    if set(official) != {r["hadm_id"] for r in labels.values()}:
        fail("the official split and the labels cover different admissions")

    per_patient = collections.defaultdict(set)
    for r in split_rows:
        per_patient[r["subject_id"]].add(r["set"])
    crossing = [s for s, v in per_patient.items() if len(v) > 1]
    if crossing:
        fail(f"{len(crossing)} patients span both official splits")

    by_hadm = {r["hadm_id"]: r["subject_id"] for r in labels.values()}
    mismatch = [h for h, r in official.items() if r["subject_id"] != by_hadm[h]]
    if mismatch:
        fail(f"subject_id differs between the official split and labels in {len(mismatch)} rows")

    for nid, r in labels.items():
        bad = {ph: r[ph] for ph in PHENOTYPES if r[ph] not in LABEL_VALUES}
        if bad:
            fail(f"note {key(nid, 'doc')} has invalid label values {bad}")
    return labels, {h: r["set"] for h, r in official.items()}


def select(export_csv, wanted):
    """Stream the export and yield rows whose note_id is wanted.

    Note text has embedded newlines, so a csv parser is required. Missing or duplicate
    notes fail: the sample is never inferred from what happened to be found.
    """
    with open(export_csv, newline="", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        col = next((c for c in TEXT_COLUMNS if c in (reader.fieldnames or [])), None)
        if col is None:
            fail(f"no text column among {TEXT_COLUMNS}; found {reader.fieldnames}")
        seen = set()
        for row in reader:
            nid = row["note_id"]
            if nid in wanted:
                if nid in seen:
                    fail(f"duplicate note_id in the export (doc_key={key(nid, 'doc')})")
                seen.add(nid)
                row["__text__"] = row[col]
                yield row
    if wanted - seen:
        fail(f"{len(wanted)} labelled notes, {len(seen)} found in the export")


# ------------------------------------------------------------- build

def build(discharge, datacard):
    labels, official = load_inputs(discharge, datacard)
    stage = root() / ".staging"
    shutil.rmtree(stage, ignore_errors=True)
    for sub in ("raw/notes", "derived/dedup", "controlled", "sealed"):
        (stage / sub).mkdir(parents=True, exist_ok=True)

    manifest, keymap, index, sets = [], [], {}, {}
    salt_hash = hashlib.sha256(salt()).hexdigest()
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    for row in select(discharge, set(labels)):
        nid = row["note_id"]
        lab = labels[nid]
        if (row["subject_id"], row["hadm_id"]) != (lab["subject_id"], lab["hadm_id"]):
            fail(f"patient/admission ids differ from the labels (doc_key={key(nid, 'doc')})")

        source = row["__text__"]
        body = source.replace("\r\n", "\n").replace("\r", "\n")
        if not body.strip():
            fail(f"empty note (doc_key={key(nid, 'doc')})")
        blob = body.encode("utf-8")
        dk, pk = key(nid, "doc"), key(lab["subject_id"], "pat")
        put(note_path(dk, stage), blob)

        clean = normalise(body)
        put(stage / "derived" / "dedup" / f"{dk}.txt", clean)
        sets[dk] = shingles(clean)

        manifest.append({
            "doc_key": dk, "sha256": hashlib.sha256(blob).hexdigest(),
            # newline normalisation changes the bytes, so the source hash is kept apart
            "source_sha256": hashlib.sha256(source.encode("utf-8")).hexdigest(),
            "bytes": len(blob), "acquired": now,
            "source": "MIMIC-IV-Note v2.2 discharge.csv", "salt_sha256": salt_hash})
        keymap.append({"doc_key": dk, "patient_key": pk, "note_id": nid,
                       "subject_id": lab["subject_id"], "hadm_id": lab["hadm_id"]})
        index[dk] = {"doc_key": dk, "patient_key": pk,
                     "raw_sha256": hashlib.sha256(blob).hexdigest(),
                     "clean_sha256": hashlib.sha256(clean.encode()).hexdigest(),
                     "split": assign(lab["subject_id"], official[lab["hadm_id"]]),
                     "dup_group": "", "status": "included"}

    blocked = deduplicate(index, sets)
    write_products(stage, labels, manifest, keymap, index)
    report(index, manifest)
    integrity(stage, labels)
    if blocked:
        fail(f"{blocked}; products left in {stage}, not published. Review them without "
             "looking at labels or predictions.")
    promote(stage)
    (root() / "sealed").chmod(0o000)
    print(f"\npublished to {root()} (sealed/ is 000)")


def deduplicate(index, sets):
    """Mark duplicate clusters. A duplicate across splits blocks publishing."""
    exact = collections.defaultdict(list)
    for dk, r in index.items():
        exact[r["clean_sha256"]].append(dk)
    exact_pairs = [(a, b, 1.0) for ks in exact.values() if len(ks) > 1
                   for a, b in itertools.combinations(sorted(ks), 2)]
    near_pairs = near_duplicates(sets)

    clusters = components(exact_pairs + near_pairs, list(index))
    for i, (_, members) in enumerate(sorted(clusters.items())):
        kind = "exact" if any(
            index[a]["clean_sha256"] == index[b]["clean_sha256"]
            for a, b in itertools.combinations(members, 2)) else "near"
        for dk in members:
            index[dk]["dup_group"] = f"{kind}-{i:03d}"

    cross_exact = [(a, b) for a, b, _ in exact_pairs if index[a]["split"] != index[b]["split"]]
    cross_near = [(a, b) for a, b, _ in near_pairs if index[a]["split"] != index[b]["split"]]
    for a, b in cross_near:
        for dk in (a, b):
            if index[dk]["status"] == "included":
                index[dk]["status"] = "pending_review"

    print(f"\n{len(clusters)} duplicate clusters; {len(cross_exact)} exact and "
          f"{len(cross_near)} near (Jaccard >= {JACCARD}) pairs across splits")
    for a, b in (cross_exact + cross_near)[:10]:
        print(f"  {a} ({index[a]['split']}) ~ {b} ({index[b]['split']})")
    if cross_exact:
        return f"{len(cross_exact)} exact duplicate pairs across splits"
    if cross_near:
        pending = sum(r["status"] == "pending_review" for r in index.values())
        return f"{len(cross_near)} near-duplicate pairs across splits ({pending} notes pending review)"
    return None


def write_products(stage, labels, manifest, keymap, index):
    put_csv(stage / "raw" / "MANIFEST.csv", manifest, list(manifest[0]))
    put_csv(stage / "controlled" / "key_map.csv", keymap, list(keymap[0]), mode=0o400)
    put_csv(stage / "controlled" / "split.csv",
            [{k: r[k] for k in ("patient_key", "doc_key", "split")} for r in index.values()],
            ["patient_key", "doc_key", "split"])
    put_csv(stage / "derived" / "note_index.csv", list(index.values()),
            list(next(iter(index.values()))))
    put_csv(stage / "sealed" / "reference.csv",
            [{"doc_key": key(nid, "doc"), "phenotype": ph, "reference": lab[ph],
              "valid": int(lab[ph] != "")}
             for nid, lab in labels.items() for ph in PHENOTYPES],
            ["doc_key", "phenotype", "reference", "valid"], mode=0o400)


def promote(stage):
    """Swap the verified staging tree in: move the old tree aside, then rename."""
    trash = root() / f".previous-{datetime.now(timezone.utc):%Y%m%dT%H%M%SZ}"
    for sub in SUBTREES:
        live = root() / sub
        if live.exists():
            trash.mkdir(parents=True, exist_ok=True)
            live.rename(trash / sub)
        (stage / sub).rename(live)
    shutil.rmtree(stage, ignore_errors=True)
    shutil.rmtree(trash, ignore_errors=True)


# ------------------------------------------------------------- verification

def report(index, manifest):
    notes = collections.Counter(r["split"] for r in index.values())
    pats, splits_of = collections.defaultdict(set), collections.defaultdict(set)
    for r in index.values():
        pats[r["split"]].add(r["patient_key"])
        splits_of[r["patient_key"]].add(r["split"])

    print(f"\ningested {len(manifest)} notes, {sum(m['bytes'] for m in manifest):,} bytes\n")
    print(f"{'split':8s} {'notes':>6s} {'pats':>6s} {'keys':>8s}")
    for s in ("build", "val", "test"):
        print(f"{s:8s} {notes[s]:>6d} {len(pats[s]):>6d} {notes[s]*len(PHENOTYPES):>8d}")
    print(f"{'total':8s} {sum(notes.values()):>6d} {len(splits_of):>6d} "
          f"{sum(notes.values())*len(PHENOTYPES):>8d}")

    if sum(notes.values()) != len(manifest):
        fail("some notes have no split")
    if set(notes) - {"build", "val", "test"}:
        fail(f"unexpected split names {set(notes)}")
    for a, b in itertools.combinations(("build", "val", "test"), 2):
        if pats[a] & pats[b]:
            fail(f"{len(pats[a] & pats[b])} patients are in both {a} and {b}")
    crossing = [p for p, s in splits_of.items() if len(s) > 1]
    if crossing:
        fail(f"{len(crossing)} patients span splits")
    print(f"\nok: every note has one split; {len(splits_of)} patients, none across splits")


def integrity(base, labels=None):
    """Cross-check every asset. An empty manifest fails rather than "matching" everything."""
    manifest = read_csv(base / "raw" / "MANIFEST.csv")
    index = read_csv(base / "derived" / "note_index.csv")
    split = read_csv(base / "controlled" / "split.csv")
    keymap = read_csv(base / "controlled" / "key_map.csv")
    ref = read_csv(base / "sealed" / "reference.csv")
    files = {p.stem for p in (base / "raw" / "notes").glob("*.txt")}
    dedup = {p.stem for p in (base / "derived" / "dedup").glob("*.txt")}

    if not manifest:
        fail("MANIFEST.csv is empty")
    sets_ = {"manifest": {m["doc_key"] for m in manifest}, "notes": files,
             "index": {r["doc_key"] for r in index}, "dedup": dedup,
             "split": {r["doc_key"] for r in split},
             "key_map": {r["doc_key"] for r in keymap},
             "reference": {r["doc_key"] for r in ref}}
    for name, s in sets_.items():
        if s != sets_["manifest"]:
            fail(f"{name} has {len(s)} doc_keys and differs from the manifest "
                 f"({len(s ^ sets_['manifest'])} differ)")
    if len(ref) != len(manifest) * len(PHENOTYPES):
        fail(f"reference has {len(ref)} rows, expected {len(manifest)} x {len(PHENOTYPES)}")
    bad = {r["reference"] for r in ref} - LABEL_VALUES
    if bad:
        fail(f"reference has invalid values {sorted(bad)}")
    for r in ref:
        if r["valid"] != str(int(r["reference"] != "")):
            fail(f"reference valid flag disagrees with the value ({r['phenotype']})")

    bad = []
    for m in manifest:
        p = note_path(m["doc_key"], base)
        if not p.exists():
            bad.append((m["doc_key"], "missing"))
        elif hashlib.sha256(p.read_bytes()).hexdigest() != m["sha256"]:
            bad.append((m["doc_key"], "hash mismatch"))
    if bad:
        fail(f"{len(bad)} note files are missing or altered")

    valid = sum(int(r["valid"]) for r in ref)
    pos = sum(r["reference"] == "1" for r in ref)
    print(f"\nkeys {len(ref):,} | valid {valid:,} | missing {len(ref)-valid} | "
          f"positive {pos:,} | negative {valid-pos:,}")
    print(f"ok: {len(manifest)} note hashes match; all seven assets share one doc_key set")
    return True


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    try:
        if cmd == "build":
            build(sys.argv[2], sys.argv[3])
        elif cmd == "verify":
            (root() / "sealed").chmod(0o500)
            try:
                integrity(root())
            finally:
                (root() / "sealed").chmod(0o000)
        else:
            sys.exit(__doc__)
    except DataError as e:
        sys.exit(f"\nfailed: {e}")
