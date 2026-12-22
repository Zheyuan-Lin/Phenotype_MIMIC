"""The output contract: only {"label": 0} or {"label": 1} is accepted."""

import pytest

from evopheno.core import parse_label


@pytest.mark.parametrize("text,want", [
    ('{"label": 0}', 0),
    ('{"label": 1}', 1),
    ('```json\n{"label": 1}\n```', 1),          # a whole-reply fence is transport packaging
    ('  {"label":0}\n', 0),
    ('{"label": true}', None),                  # boolean
    ('{"label": "1"}', None),                   # string
    ('{"label": 1.0}', None),                   # must be an integer
    ('{"label": 0.5}', None),
    ('{"label": null}', None),
    ('{"label": "UNKNOWN"}', None),
    ('{"label": 1, "reason": "x"}', None),      # extra key
    ('{"label": 1, "label": 0}', None),         # duplicate key
    ('The answer is {"label": 1}', None),       # prose around it
    ('{"label": 1} because', None),
    ('Sure:\n```json\n{"label": 1}\n```', None),
    ('', None),
    ('[1]', None),
    ('{"label": 1}{"label": 0}', None),         # two objects
    ('{"label": 1}\n{"label": 1}', None),
    ('{}', None),                               # missing label
    ('{"answer": 1}', None),
    ('{"label": 1', None),                      # malformed
    ('{"label": 2}', None),                     # not 0 or 1
    ('{"label": -1}', None),
    ('```\n{"label": 0}\n```\n```\n{"label": 1}\n```', None),
])
def test_only_frozen_binary_format(text, want):
    assert parse_label(text) == want


def test_a_missing_reply_is_not_a_label():
    assert parse_label(None) is None
