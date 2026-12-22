"""Skill registry. Each skill is a plain function `(task, args) -> observation`.

A skill declares what it should correct and what it may get wrong; it never returns
a label, and an empty result means not found, not absent.
"""

import dataclasses
import hashlib
import json

from ..core import fail
from . import criteria as _criteria
from . import discovery as _discovery
from . import events as _events
from . import text as _text

MAX_LINES = 40
MAX_CONCEPTS = 12
MAX_TERM_CHARS = 60


@dataclasses.dataclass(frozen=True)
class Tool:
    name: str
    # argument description shown to the model
    args: dict
    purpose: str
    # expected corrections / possible errors; recorded, never shown to the model
    corrects: str
    risks: str
    run: callable

    def spec(self):
        return {"name": self.name, "purpose": self.purpose, "args": self.args}


def _lines(task, ids):
    units = {u["id"]: u["text"] for u in task.units}
    return [{"line": i, "text": units[i]} for i in ids]


def _list_arg(args, name, *, limit=None):
    value = args.get(name)
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, list) or not value:
        fail(f"{name} must be a non-empty array")
    if limit and len(value) > limit:
        fail(f"{name} takes at most {limit} items")
    return value


def _terms(args, name):
    """A non-empty list of 1-12 non-empty strings of at most 60 characters."""
    terms = _list_arg(args, name, limit=MAX_CONCEPTS)
    if not all(isinstance(t, str) and t.strip() for t in terms):
        fail(f"each {name} term must be a non-empty string")
    if any(len(t) > MAX_TERM_CHARS for t in terms):
        fail(f"each {name} term is at most {MAX_TERM_CHARS} characters")
    return terms


def digest(names):
    """Digest of the tool specs the model sees, recorded in run.json."""
    blob = json.dumps([TOOLS[n].spec() for n in names], sort_keys=True)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:16]


def search_note(task, args):
    queries = _terms(args, "queries")
    hits = _text.search(task.note, queries)
    ids = list(dict.fromkeys(h[0] for h in hits))
    return {"lines": _lines(task, ids[:MAX_LINES]), "matched_lines": len(ids),
            "note": "no match means not found by this search, not absent"}


def read_context(task, args):
    radius = args.get("radius", 2)
    if isinstance(radius, bool) or not isinstance(radius, int) or not 0 <= radius <= 10:
        fail("radius must be an integer between 0 and 10")
    return {"lines": _lines(task, _text.context(task.note, args["anchor"], radius))}


def discover_evidence(task, args):
    """S8: spelling variants of the model's terms, searched and grouped by section, with numbers."""
    concepts = _terms(args, "concepts")
    sections = _text.sections(task.note)
    units = {u["id"]: u for u in task.units}
    asked, hit_ids = [], []
    for concept in concepts:
        forms, truncated = _discovery.variants(concept)
        asked.append({"concept": concept, "variants": forms, "truncated": truncated})
        hit_ids += [h[0] for h in _text.search(task.note, forms)]
    ordered = [u for u in units if u in set(hit_ids)]
    grouped = {}
    for line in ordered[:MAX_LINES]:
        grouped.setdefault(sections.get(line, ""), []).append(
            {"line": line, "text": units[line]["text"],
             "numbers": _discovery.numbers(units[line]["text"])})
    return {"concepts": asked, "sections": grouped, "matched_lines": len(ordered),
            "note": "no match means not found by this search, not absent"}


def analyze_events(task, args):
    """S9: bind the model's events to note lines; conflicting events stay side by side."""
    items = [_events.check(i) for i in _list_arg(args, "items", limit=MAX_LINES)]
    units = {u["id"]: u["text"] for u in task.units}
    for item in items:
        if item["line"] not in units:
            fail(f"line {item['line']!r} does not exist")
        item["text"] = units[item["line"]]
    return {"events": items}


def verify_criteria(task, args):
    """S10: file the model's claims against the card's positive rule, limit and time window.

    Nothing is judged and no label is returned. A criterion claimed both met and not_met
    keeps both line sets and becomes unresolved with conflict=true.
    """
    if not task.criteria:
        fail("no frozen criteria for this phenotype")
    known = {c["id"]: c for c in task.criteria["criteria"]}
    units = {u["id"] for u in task.units}
    claims = {}
    for claim in args.get("claims") or ():
        if not isinstance(claim, dict):
            fail("each claim must be an object")
        cid = claim.get("criterion_id")
        if cid not in known:
            fail(f"unknown criterion {cid!r}; choose from {sorted(known)}")
        status = claim.get("status")
        if status not in _criteria.CLAIM_STATUSES:
            fail(f"status must be one of {list(_criteria.CLAIM_STATUSES)}")
        lines = claim.get("lines") or []
        if not isinstance(lines, list):
            fail("lines must be an array of line ids")
        bad = [line for line in lines if line not in units]
        if bad:
            fail(f"lines do not exist: {bad[:5]}")
        claims.setdefault(cid, {}).setdefault(status, [])
        claims[cid][status] += [line for line in lines if line not in claims[cid][status]]
    rows = []
    for c in task.criteria["criteria"]:
        by_status = claims.get(c["id"], {})
        conflict = "met" in by_status and "not_met" in by_status
        decided = [s for s in ("met", "not_met") if s in by_status]
        status = decided[0] if len(decided) == 1 else "unresolved"
        rows.append({"criterion_id": c["id"], "kind": c["kind"], "text": c["text"],
                     "status": status, "conflict": conflict,
                     "lines": {s: by_status[s] for s in by_status}})
    return {"criteria": rows,
            "note": "insufficient_alone limits what a single clue proves; it never "
                    "decides the label. unresolved means no evidence yet, not refuted. "
                    "The label is yours."}


TOOLS = {t.name: t for t in (
    Tool("search_note",
         {"queries": f"array of 1-{MAX_CONCEPTS} literal terms, each at most "
                     f"{MAX_TERM_CHARS} characters (case-insensitive)"},
         f"Find lines containing exact words you already know. Returns at most "
         f"{MAX_LINES} lines.",
         corrects="key sentences missed in a long note",
         risks="a hit is not a positive; a miss read as negative",
         run=search_note),
    Tool("read_context", {"anchor": "line id", "radius": "lines on each side, 0-10"},
         "Re-read the lines around one line to check negation, who it is about, or timing.",
         corrects="negation or subject misread out of context", risks="none", run=read_context),
    Tool("discover_evidence",
         {"concepts": f"array of 1-{MAX_CONCEPTS} terms, each at most {MAX_TERM_CHARS} "
                      "characters"},
         "S8: use when the target may be written as an abbreviation, a spelling variant "
         "or in another section (e.g. 'C. diff' / 'c-diff', 'CHF'). Searches variants of "
         "your terms, groups hits by section, and lists numbers with units on each line.",
         corrects="clues missed under synonyms, abbreviations or other sections",
         risks="ambiguous abbreviations cause false hits; a miss read as an exclusion",
         run=discover_evidence),
    Tool("analyze_events",
         {"items": "array of {line, event, subject, temporality, assertion, status}; "
                   "subject: patient|family|unknown; temporality: historical|admission|"
                   "during_stay|unknown; assertion: confirmed|negated|suspected|"
                   "conditional|unknown; status: active|resolved|recurrent|unknown"},
         "S9: use when a mention may be past history, about a family member, negated, "
         "suspected or resolved. List the events you found with these attributes; the "
         "tool checks each line id and returns them side by side, conflicts kept.",
         corrects="confusing history with this stay, patient with family, negated with suspected",
         risks="attributes the model filled wrongly get treated as verified", run=analyze_events),
    Tool("verify_criteria",
         {"claims": "array of {criterion_id, status: met|not_met|unresolved, lines}; "
                    "omit to read the criteria"},
         "S10: use before submitting when the definition has several parts (and/or, a "
         "time window, an 'insufficient alone' limit). Call with no claims to read the "
         "criteria, then mark each met / not_met / unresolved with line ids.",
         corrects="an insufficient clue taken as proof; out-of-window evidence; "
                  "half of a composite rule",
         risks="the model claims a composite rule met when only part holds", run=verify_criteria),
)}
