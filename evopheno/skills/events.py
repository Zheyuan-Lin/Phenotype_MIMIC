"""S9 event vocabulary and structural check.

The model files each event with subject, time, assertion and status; this module only
checks the values. Conflicting events are kept side by side and never merged or judged.
`unknown` is legal in every dimension so the model never has to invent a value.
"""

from ..core import fail

SUBJECTS = ("patient", "family", "unknown")
# historical vs admission is the whole difference between the *_past and *_complication pairs
TEMPORALITY = ("historical", "admission", "during_stay", "unknown")
ASSERTIONS = ("confirmed", "negated", "suspected", "conditional", "unknown")
STATUSES = ("active", "resolved", "recurrent", "unknown")

EVENT_FIELDS = ("line", "event", "subject", "temporality", "assertion", "status")

_DIMENSIONS = {"subject": SUBJECTS, "temporality": TEMPORALITY,
               "assertion": ASSERTIONS, "status": STATUSES}


def check(item):
    """Validate one event and return a normalised copy.

    A misspelt value fails rather than becoming `unknown`, which would turn a
    negation into uncertainty.
    """
    if not isinstance(item, dict):
        fail(f"an event must be an object, got {type(item).__name__}")
    missing = [f for f in EVENT_FIELDS if f not in item]
    if missing:
        fail(f"event is missing {missing}; use unknown rather than omitting a field")
    extra = sorted(set(item) - set(EVENT_FIELDS))
    if extra:
        fail(f"event has unknown fields {extra}; allowed {list(EVENT_FIELDS)}")
    for field in ("line", "event"):
        if not isinstance(item[field], str) or not item[field].strip():
            fail(f"event {field} must be a non-empty string")
    out = {"line": item["line"].strip(), "event": item["event"].strip()}
    for field, allowed in _DIMENSIONS.items():
        value = item[field]
        if not isinstance(value, str) or value.strip().lower() not in allowed:
            fail(f"invalid event {field} {value!r}; allowed {list(allowed)}")
        out[field] = value.strip().lower()
    return out
