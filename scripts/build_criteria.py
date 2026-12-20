#!/usr/bin/env python3
"""从冻结卡包机械生成 S10 条件集(criteria-v2)。

    python3 scripts/build_criteria.py cards.json criteria.json

每张卡三条:Positive rule、Insufficient alone、Time window 的整段原文。没有任何
人工解读(不切分、不判 AND/OR、不写阈值),所以条件集只是卡的另一种排列,
随卡的摘要一起固定,不需要另行签核。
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
    ap.add_argument("cards", help="build_cards.py 的产物")
    ap.add_argument("target", help="写出的条件集(JSON)")
    args = ap.parse_args()
    try:
        blob, loaded = build(args.cards)
    except DataError as err:
        print(f"拒绝:{err}", file=sys.stderr)
        return 1
    pathlib.Path(args.target).write_text(
        json.dumps(blob, ensure_ascii=False, indent=1, sort_keys=True) + "\n",
        encoding="utf-8")
    total = sum(len(v["criteria"]) for v in blob["phenotypes"].values())
    print(f"写出 {len(blob['phenotypes'])} 个表型、{total} 条条件 → {args.target}")
    print(f"criteria_digest={loaded['digest'][:16]}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
