"""Shared vocabulary: phenotypes, final states, errors and strict label parsing.

A final state is "0", "1" or "FAIL". FAIL is a run state, not a clinical judgement.
"""

import json
import re

PHENOTYPES = (
    "alcohol_abuse", "c_diff_complication", "c_diff_past", "dementia",
    "depression", "diabetes_type_1", "diabetes_type_2", "hfpef", "hfref",
    "hypertension", "metastatic_cancer", "obesity", "rheumatoid_arthritis",
    "sle", "vte_complication", "vte_past",
)

FINAL_STATES = ("0", "1", "FAIL")

SPLITS = ("build", "val", "test")


class DataError(RuntimeError):
    """An input, configuration or artifact violates the protocol. Always fatal."""


class ConfigBlocked(DataError):
    """A configuration-level block (route, model identity, host). Stops the whole run."""


def fail(msg):
    raise DataError(msg)


def _unique_keys(pairs):
    keys = [k for k, _ in pairs]
    if len(keys) != len(set(keys)):
        raise ValueError("duplicate key")
    return dict(pairs)


# A reply wrapped in exactly one code fence; nothing outside the fence is allowed.
_FENCE = re.compile(r"\A```[A-Za-z0-9_+-]*[ \t]*\r?\n(.*?)\r?\n?```\Z", re.DOTALL)


def unfence(text):
    stripped = (text or "").strip()
    found = _FENCE.match(stripped)
    return found.group(1).strip() if found else stripped


def parse_object(text):
    """The whole reply must be one JSON object with no prose and no duplicate keys."""
    body = unfence(text)
    if not (body.startswith("{") and body.endswith("}")):
        return None
    try:
        parsed = json.loads(body, object_pairs_hook=_unique_keys)
    except ValueError:
        return None
    return parsed if isinstance(parsed, dict) else None


def label_of(obj):
    """`{"label": 0|1}` -> 0 or 1. Booleans, floats, strings and extra keys -> None."""
    if not isinstance(obj, dict) or set(obj) != {"label"}:
        return None
    value = obj["label"]
    if type(value) is not int or value not in (0, 1):
        return None
    return value


def parse_label(text):
    return label_of(parse_object(text))
