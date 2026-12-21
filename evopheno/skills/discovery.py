"""S8 search helpers with no clinical knowledge.

The model supplies the surface forms it wants (CHF, congestive heart failure, LVEF); this
module only expands spelling variants, extracts numbers with units, and groups by section.
There is deliberately no synonym or drug table: it would be our own clinical prior,
which the zero-shot baseline does not get.
"""

import re

from ..core import fail

# In-term separators: "C. difficile", "C.difficile", "C difficile", "c-diff".
_SEPARATORS = re.compile(r"[.\s\-/_]+")

# One joiner per variant (no Cartesian product, which explodes for multi-word terms).
_JOINERS = ("", " ", "-", ".", ". ")

# Cap per concept; truncation is reported so a miss is never silently partial.
MAX_VARIANTS = 24

# A list of measurement units, not of diseases.
MEASUREMENT_UNITS = ("%", "kg/m2", "kg/m²", "mg/dL", "mEq/L", "g/dL", "mmHg",
                     "mmol/L", "mcg", "mg", "kg", "mL", "cm", "mm", "bpm",
                     "lbs", "lb", "g", "L")

_NUMBER = re.compile(r"(?<![0-9.])(\d+(?:\.\d+)?)\s*"
                     r"(%|[A-Za-z][A-Za-z/²0-9]{0,7})?")

# Raw text returned to the left of each number. Which word is the metric is left to the
# model ("Last LVEF was 55%" must not be labelled "was").
_LOOKBEHIND = 32


def _plurals(token):
    """Singular/plural forms of the last word; abbreviations (all caps or digits) are kept."""
    out = {token}
    if token.upper() == token or any(c.isdigit() for c in token):
        return out
    lowered = token.lower()
    if lowered.endswith("ies") and len(token) > 3:
        out.add(token[:-3] + "y")
    elif lowered.endswith("is") and len(token) > 2:
        out.add(token[:-2] + "es")      # metastasis → metastases
    elif lowered.endswith(("ses", "xes", "zes", "ches", "shes")):
        out.add(token[:-2])
    elif lowered.endswith("s") and len(token) > 1:
        out.add(token[:-1])
    else:
        out.add(token + "s")
        if lowered.endswith(("s", "x", "z", "ch", "sh")):
            out.add(token + "es")
    return out


def variants(term):
    """Concept -> (sorted spelling variants, truncated). Case is handled by text.search."""
    if not isinstance(term, str) or not term.strip():
        fail("search concepts must not be blank")
    tokens = [t for t in _SEPARATORS.split(term.strip()) if t]
    if not tokens:
        fail(f"search concept {term!r} has nothing to search for")
    out = {term.strip()}
    for joiner in _JOINERS:
        out.add(joiner.join(tokens))
        for last in _plurals(tokens[-1]):
            out.add(joiner.join(tokens[:-1] + [last]))
    ordered = sorted(v for v in out if v.strip())
    return ordered[:MAX_VARIANTS], len(ordered) > MAX_VARIANTS


def numbers(unit_text):
    """Numbers in one line -> [{value, unit, before, span}]; span is a byte range in the line.

    Nothing is compared or interpreted.
    """
    if not isinstance(unit_text, str):
        fail(f"numbers() needs a string, got {type(unit_text).__name__}")
    found = []
    for match in _NUMBER.finditer(unit_text):
        unit = (match.group(2) or "").strip()
        if unit and unit not in MEASUREMENT_UNITS:
            # an unknown suffix ("55 year") is not a unit; the number is still returned
            unit = ""
        before = unit_text[max(0, match.start() - _LOOKBEHIND):match.start()]
        start = len(unit_text[:match.start()].encode("utf-8"))
        end = start + len(match.group(0).rstrip().encode("utf-8"))
        found.append({"value": float(match.group(1)), "unit": unit,
                      "before": before.strip(), "span": [start, end]})
    return found
