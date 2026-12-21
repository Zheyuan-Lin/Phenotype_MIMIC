#!/usr/bin/env python3
"""Turn the prose definition cards into 16 machine-readable cards.

    python3 scripts/build_cards.py docs/MIPA_Definition_Cards_EN.md cards.json

Text is copied verbatim from each `### NN · Title (`phenotype`)` section: the question
under the heading, Positive rule, Insufficient alone and Time window. Everything after
"Reviewer notes only" (synthetic examples, review questions, sources) is left out.
"""

import argparse
import hashlib
import json
import pathlib
import re
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

from evopheno.core import PHENOTYPES, DataError, fail          # noqa: E402
from evopheno.skills.definitions import make_card              # noqa: E402

HEADING = re.compile(r"^###\s+(\d{2})\s+·\s+(.+?)\s+\(`([a-z0-9_]+)`\)\s*$")
BULLET = re.compile(r"^-\s+\*\*(.+?)\*\*\s+[—-]\s+(.+?)\s*$")
FIELDS = {"Positive rule": "inclusion",
          "Insufficient alone": "exclusion",
          "Time window": "time_window"}
NO_MENTION = "NEG"


def parse(text):
    """Prose -> [card dict]. A missing, repeated or unknown field fails."""
    # Cut at the reviewer section: it reuses `### NN ·` headings.
    head, _, _ = text.partition("\n## Reviewer notes only")
    cards, current = [], None
    for line in head.splitlines():
        found = HEADING.match(line)
        if found:
            number, title, phenotype = found.groups()
            if phenotype not in PHENOTYPES:
                fail(f"card {number}: phenotype {phenotype!r} is not one of the 16")
            current = {"phenotype": phenotype, "definition_text": "",
                       "_number": number, "_title": title}
            cards.append(current)
            continue
        if current is None:
            continue
        item = BULLET.match(line)
        if item:
            name, body = item.groups()
            if name in FIELDS:
                if current.get(FIELDS[name]):
                    fail(f"{current['phenotype']}: {name} appears twice")
                current[FIELDS[name]] = body
        elif line.strip() and not current["definition_text"]:
            # the first sentence under the heading is the card's question
            current["definition_text"] = line.strip()
    return cards


def convert(path, *, revision):
    parsed = parse(pathlib.Path(path).read_text(encoding="utf-8"))
    seen = [c["phenotype"] for c in parsed]
    if len(set(seen)) != len(seen):
        fail(f"duplicate phenotypes: {sorted(p for p in seen if seen.count(p) > 1)}")
    absent = sorted(set(PHENOTYPES) - set(seen))
    if absent:
        fail(f"no cards for {absent}")
    out = []
    for card in sorted(parsed, key=lambda c: c["_number"]):
        empty = [f for f in ("definition_text", "inclusion", "exclusion", "time_window")
                 if not card.get(f)]
        if empty:
            fail(f"{card['phenotype']} is missing {empty}")
        out.append(make_card(
            phenotype=card["phenotype"], definition_text=card["definition_text"],
            inclusion=card["inclusion"], exclusion=card["exclusion"],
            time_window=card["time_window"], no_mention=NO_MENTION,
            source=f"MIPA_Definition_Cards_EN.md · {card['_number']} {card['_title']}",
            revision=revision))
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("source", help="MIPA_Definition_Cards_EN.md")
    ap.add_argument("target", help="card file to write (JSON)")
    ap.add_argument("--revision", default="EN-draft-2026-12-20")
    args = ap.parse_args()
    try:
        cards = convert(args.source, revision=args.revision)
    except DataError as err:
        print(f"refused: {err}", file=sys.stderr)
        return 1
    definitions = hashlib.sha256(json.dumps({c["phenotype"]: c["sha256"] for c in cards},
                                            sort_keys=True).encode()).hexdigest()
    blob = {"schema": "cards-v1.1", "no_mention_policy": NO_MENTION,
            "definitions_sha256": definitions,
            "source_sha256": hashlib.sha256(pathlib.Path(args.source).read_bytes()).hexdigest(),
            "cards": cards}
    pathlib.Path(args.target).write_text(
        json.dumps(blob, ensure_ascii=False, indent=1, sort_keys=True) + "\n",
        encoding="utf-8")
    print(f"wrote {len(cards)} cards -> {args.target}; definitions_sha256={definitions[:16]}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
