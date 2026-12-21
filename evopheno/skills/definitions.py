"""Definition cards and the read-only library.

A card's sha256 is computed from its fields and rechecked on every read; a mismatch
stops the configuration. Definitions are never edited in place: a fix is a new revision.
"""

import hashlib
import json

from ..core import PHENOTYPES, fail

# v3 is binary, so the only no-mention rule is NEG (= 0).
NO_MENTION_POLICIES = ("NEG",)

CARD_FIELDS = ("phenotype", "definition_text", "inclusion", "exclusion",
               "time_window", "no_mention", "source", "revision")


def card_digest(card):
    """SHA-256 of the canonical JSON of the eight card fields."""
    payload = json.dumps({f: card[f] for f in CARD_FIELDS},
                         sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def make_card(**fields):
    """Validate a card and attach its digest."""
    missing = [f for f in CARD_FIELDS if f not in fields]
    if missing:
        fail(f"card is missing fields {missing}")
    extra = sorted(set(fields) - set(CARD_FIELDS) - {"sha256", "hash_scheme"})
    if extra:
        fail(f"card has unknown fields {extra}")
    if fields["phenotype"] not in PHENOTYPES:
        fail(f"phenotype {fields['phenotype']!r} is not one of the 16")
    if fields["no_mention"] not in NO_MENTION_POLICIES:
        fail(f"invalid no-mention rule {fields['no_mention']!r}; "
             f"allowed {list(NO_MENTION_POLICIES)}")
    # Strings only: a list could be mutated after the digest was taken.
    for field in CARD_FIELDS:
        if not isinstance(fields[field], str):
            fail(f"card field {field} must be a string, got {type(fields[field]).__name__}")
    for field in ("definition_text", "source", "revision", "inclusion",
                  "exclusion", "time_window"):
        if not fields[field].strip():
            fail(f"card field {field} must not be blank")
    card = {f: fields[f] for f in CARD_FIELDS}
    digest = card_digest(card)
    if "sha256" in fields and fields["sha256"] != digest:
        fail(f"card {card['phenotype']}: declared hash {fields['sha256']!r} != {digest!r}")
    return {**card, "sha256": digest}


class Library:
    """Read-only set of cards, one per phenotype."""

    def __init__(self, cards):
        self._cards = {}
        for card in cards:
            made = make_card(**card)
            if made["phenotype"] in self._cards:
                fail(f"duplicate card for {made['phenotype']}")
            self._cards[made["phenotype"]] = made

    def read(self, phenotype):
        if phenotype not in self._cards:
            fail(f"no card for {phenotype!r}")
        card = dict(self._cards[phenotype])
        if card_digest(card) != card["sha256"]:
            fail(f"card {phenotype}: digest does not match its content")
        return card

    def covers(self, scope):
        absent = sorted(set(scope) - set(self._cards))
        if absent:
            fail(f"no cards for {absent}")
        return True

    def digest(self):
        """Digest of the whole card set, recorded in run.json."""
        revisions = {p: (c["revision"], c["sha256"]) for p, c in self._cards.items()}
        blob = json.dumps(revisions, sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:16]


def load_library(path):
    blob = json.loads(open(path, encoding="utf-8").read())
    return Library(blob["cards"] if isinstance(blob, dict) else blob)
