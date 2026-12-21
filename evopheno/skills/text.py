"""Note coordinates: physical lines numbered L0001.., byte offsets into the raw UTF-8 note.

Line breaks are never rewritten. Blank lines take a number but are not evidence units.
"""

import re

from ..core import fail


def _spans(blob):
    """Byte spans of every physical line, excluding the newline; CRLF is one newline."""
    out, start, i, n = [], 0, 0, len(blob)
    while i < n:
        if blob[i:i + 2] == b"\r\n":
            out.append((start, i))
            i += 2
            start = i
        elif blob[i:i + 1] in (b"\n", b"\r"):
            out.append((start, i))
            i += 1
            start = i
        else:
            i += 1
    if start < n:
        out.append((start, n))
    return out


def all_units(raw):
    """Every physical line, blank ones included; blank lines still take a number."""
    blob = raw.encode("utf-8")
    return [{"id": f"L{i:04d}", "start": s, "end": e,
             "text": blob[s:e].decode("utf-8")}
            for i, (s, e) in enumerate(_spans(blob), 1)]


def units(raw):
    """Evidence units: lines with visible text. Blank and whitespace-only lines are numbered
    but excluded (8% of Build lines are whitespace-only)."""
    return [u for u in all_units(raw) if u["text"].strip()]


def search(raw, queries):
    """Literal per-line search -> [(unit_id, start, end)] as global byte offsets.

    ASCII case-insensitive. Hits of one term do not overlap; different terms may.
    No hit returns an empty list, never a label.
    """
    if isinstance(queries, str):
        queries = [queries]
    blob = raw.encode("utf-8")
    hits = []
    for rank, query in enumerate(queries):
        needle = query.encode("utf-8").lower()
        if not needle:
            fail("search terms must not be empty")
        for unit in units(raw):
            hay = blob[unit["start"]:unit["end"]].lower()
            at = 0
            while True:
                found = hay.find(needle, at)
                if found < 0:
                    break
                start = unit["start"] + found
                hits.append((unit["id"], start, start + len(needle), rank))
                at = found + len(needle)
    hits.sort(key=lambda h: (h[1], h[2], h[3]))
    return [(unit_id, start, end) for unit_id, start, end, _ in hits]


def context(raw, anchor, radius):
    """Unit ids within `radius` evidence units of `anchor`, in note order."""
    if radius < 0:
        fail(f"radius must not be negative: {radius}")
    ids = [u["id"] for u in units(raw)]
    if anchor not in ids:
        fail(f"anchor {anchor!r} is not an evidence unit (e.g. {ids[:5]})")
    at = ids.index(anchor)
    return ids[max(at - radius, 0):at + radius + 1]


# Section headers are recognised by layout only, never by vocabulary.
_LABELLED = re.compile(r"^([A-Z][A-Za-z0-9 /()&',.-]{0,59}?):\s*(.*)$")
# An all-caps header needs two or more words and no digits, so DM2 or HTN are not headers.
_SHOUTED = re.compile(r"^[A-Z][A-Z/&'.-]*(?: +[A-Z][A-Z/&'.-]*)+$")


def _header(line):
    """Header label or None. `Label: content` on one line counts, as does an all-caps line."""
    stripped = line.strip()
    if not stripped:
        return None
    found = _LABELLED.match(stripped)
    if found:
        return found.group(1).strip()
    if _SHOUTED.match(stripped) and any(c.isalpha() for c in stripped):
        return stripped.rstrip(":").strip()
    return None


def sections(raw):
    """Evidence unit id -> its section label ("" before the first header). Layout only."""
    current, out = "", {}
    for unit in all_units(raw):
        label = _header(unit["text"])
        if label is not None:
            current = label
        if unit["text"].strip():
            out[unit["id"]] = current
    return out
