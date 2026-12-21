#!/usr/bin/env python3
"""Generate the S10 criteria (criteria-v2) from a frozen card file.

    python3 scripts/build_criteria.py cards.json criteria.json

Three criteria per card: the whole Positive rule, Insufficient alone and Time window
fields. Nothing is interpreted (no splitting, no AND/OR, no thresholds), so the
criteria are just a rearrangement of the cards and need no separate sign-off.
"""

import argparse
import json
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from evopheno import DataError                                    # noqa: E402
from evopheno.skills import criteria as _criteria                 # noqa: E402
from evopheno.skills.definitions import Library                   # noqa: E402


def build(cards_path):
    blob = json.loads(pathlib.Path(cards_path).read_text(encoding="utf-8"))
    library = Library(blob["cards"] if isinstance(blob, dict) else blob)
    out = _criteria.derive(library)
    return out, _criteria.load(out, library)


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("cards", help="output of build_cards.py")
    ap.add_argument("target", help="criteria file to write (JSON)")
    args = ap.parse_args()
    try:
        blob, loaded = build(args.cards)
    except DataError as err:
        print(f"refused: {err}", file=sys.stderr)
        return 1
    pathlib.Path(args.target).write_text(
        json.dumps(blob, ensure_ascii=False, indent=1, sort_keys=True) + "\n",
        encoding="utf-8")
    total = sum(len(v["criteria"]) for v in blob["phenotypes"].values())
    print(f"wrote {len(blob['phenotypes'])} phenotypes, {total} criteria -> {args.target}")
    print(f"criteria_digest={loaded['digest'][:16]}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
