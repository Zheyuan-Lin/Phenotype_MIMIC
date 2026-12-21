"""S10 criteria (criteria-v2): the three parts of each card, as whole field text.

Each card has a positive rule, an insufficient-alone limit and a time window; each
phenotype gets exactly those three, never split, rewritten or given thresholds:

    <phenotype>.I  positive_rule       the complete rule; and/or clauses stay for the model
    <phenotype>.L  insufficient_alone  a clue that alone cannot prove the rule; not a veto
    <phenotype>.T  time_window         which evidence is in scope

Splitting a rule by hand cannot be checked against the card (modifiers get dropped, local
limits become global exclusions); whole fields leave nothing to interpret or sign off.
"""

import hashlib
import json

from ..core import PHENOTYPES, fail

SCHEMA = "criteria-v2"

# kind -> card field, in output order
KINDS = {"positive_rule": "inclusion",
         "insufficient_alone": "exclusion",
         "time_window": "time_window"}
_TAGS = {"positive_rule": "I", "insufficient_alone": "L", "time_window": "T"}

# claim statuses; unresolved is the default: no evidence is not the same as not met
CLAIM_STATUSES = ("met", "not_met", "unresolved")


def derive(library):
    """Library -> criteria object: three whole-field criteria per card."""
    phenotypes = {}
    for phenotype in PHENOTYPES:
        card = library.read(phenotype)
        phenotypes[phenotype] = {"criteria": [
            {"id": f"{phenotype}.{_TAGS[kind]}", "kind": kind, "text": card[field]}
            for kind, field in KINDS.items()]}
    return {"schema": SCHEMA, "phenotypes": phenotypes}


def load(blob, library):
    """Criteria blob x library -> {"schema", "digest", "phenotypes"}, or DataError.

    Exactly one I, L and T per phenotype, each equal to the full card field.
    """
    if not isinstance(blob, dict):
        fail(f"criteria must be an object, got {type(blob).__name__}")
    if blob.get("schema") != SCHEMA:
        fail(f"criteria schema is {blob.get('schema')!r}; only {SCHEMA!r} is accepted")
    entries = blob.get("phenotypes")
    if not isinstance(entries, dict):
        fail("criteria lack a phenotypes mapping")
    if set(entries) != set(PHENOTYPES):
        fail(f"criteria must cover the 16 phenotypes; missing "
             f"{sorted(set(PHENOTYPES) - set(entries))}, extra {sorted(set(entries) - set(PHENOTYPES))}")

    out = {}
    for phenotype in PHENOTYPES:
        items = (entries[phenotype] or {}).get("criteria")
        if not isinstance(items, list):
            fail(f"{phenotype}: no criteria list")
        card = library.read(phenotype)
        kinds = [i.get("kind") if isinstance(i, dict) else None for i in items]
        if sorted(kinds, key=str) != sorted(KINDS):
            fail(f"{phenotype}: needs exactly one of each {sorted(KINDS)}, got {kinds}")
        criteria = []
        for item in sorted(items, key=lambda i: list(KINDS).index(i["kind"])):
            if set(item) != {"id", "kind", "text"}:
                fail(f"{phenotype}: criterion fields must be id/kind/text, got {sorted(item)}")
            want_id = f"{phenotype}.{_TAGS[item['kind']]}"
            if item["id"] != want_id:
                fail(f"{phenotype}: the {item['kind']} criterion id must be {want_id}")
            source = card[KINDS[item["kind"]]]
            if item["text"] != source:
                fail(f"{item['id']}: text is not the whole card field {KINDS[item['kind']]}; "
                     "criteria cannot be split or rewritten")
            criteria.append(dict(item))
        out[phenotype] = {"criteria": criteria, "revision": card["revision"],
                          "card_sha256": card["sha256"]}
    return {"schema": SCHEMA, "digest": digest(blob), "phenotypes": out}


def digest(blob):
    """Version digest over schema and phenotypes only."""
    payload = json.dumps({"schema": blob.get("schema"),
                          "phenotypes": blob.get("phenotypes")},
                         sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()
