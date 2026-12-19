#!/usr/bin/env python3
"""定义卡签核 —— 把 PENDING 的未提及政策换成已批准的值(验收项 Z03)。

    # 1. 生成待签表(每张卡一行,政策留空)
    python3 scripts/sign_cards.py template cards.json review.json

    # 2. 两位复核者填完 review.json 的 policy 与 reviewers 后,冻结
    python3 scripts/sign_cards.py freeze cards.json review.json frozen_cards.json

**本脚本不代签。** 它只做三件事:把散文稿转出的卡摆成待签表、核对两位复核者
都签了名、把签好的政策写回卡并重算摘要。政策本身是临床决定 ——
`NEG` 表示"全文已核实且未提及即判阴性",`UNKNOWN` 表示"未提及不足以判断"。
两者会改变每一张卡的阴性率,所以要逐卡留名,不能一键全填。

Z03 的通过条件是「恰好 16 张已批准且摘要匹配」。只要还有一张 PENDING,
调度器就会在正式分区上拒绝整轮(`PROVISIONAL_SPLITS` 只含 fixture 与 synthetic)。
"""

import argparse
import hashlib
import json
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from evopheno import DataError, Library                            # noqa: E402
from evopheno.contract import PHENOTYPES, fail                     # noqa: E402
from evopheno.skills.definitions import CARD_FIELDS, make_card     # noqa: E402

APPROVED = ("NEG", "UNKNOWN")       # PENDING 不是一个可批准的值


def load(path):
    blob = json.loads(pathlib.Path(path).read_text(encoding="utf-8"))
    return blob if isinstance(blob, dict) else {"cards": blob}


def template(args):
    """待签表:每张卡一行,政策与复核者留空,另附卡的摘要供比对。"""
    cards = load(args.cards)["cards"]
    rows = [{"phenotype": c["phenotype"],
             "card_sha256": c["sha256"],
             "definition_text": c["definition_text"],
             "time_window": c["time_window"],
             "no_mention": "",                 # 填 NEG 或 UNKNOWN
             "reviewers": [],                  # 两位复核者的姓名或工号
             "note": ""} for c in cards]
    pathlib.Path(args.target).write_text(
        json.dumps({"schema": "card-review-v1", "rows": rows},
                   ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(f"待签表 → {args.target}({len(rows)} 行)")
    print(f"每行填 no_mention({' 或 '.join(APPROVED)})与两位 reviewers,再跑 freeze")
    return 0


def freeze(args):
    source = load(args.cards)
    cards = {c["phenotype"]: c for c in source["cards"]}
    review = load(args.review)["rows"]
    seen = {}

    for row in review:
        name = row["phenotype"]
        if name not in cards:
            fail(f"待签表里的 {name!r} 不在卡包内")
        if name in seen:
            fail(f"{name} 在待签表里出现了两次")
        card = cards[name]
        # **卡变了签名就作废。** 摘要对不上说明签的不是这一版。
        if row.get("card_sha256") != card["sha256"]:
            fail(f"{name} 的摘要与签核时不符:签的是 "
                 f"{str(row.get('card_sha256'))[:12]},现在是 {card['sha256'][:12]} "
                 "—— 卡改过就要重签")
        policy = (row.get("no_mention") or "").strip()
        if policy not in APPROVED:
            fail(f"{name} 的未提及政策是 {policy!r} —— 必须是 "
                 f"{list(APPROVED)} 之一,PENDING 不算已批准")
        reviewers = [r for r in (row.get("reviewers") or []) if str(r).strip()]
        if len(set(reviewers)) < 2:
            fail(f"{name} 只有 {len(set(reviewers))} 位复核者 —— Z03 要两位,"
                 "且不能是同一个人签两次")
        seen[name] = {"policy": policy, "reviewers": sorted(set(reviewers)),
                      "note": row.get("note", "")}

    absent = sorted(set(PHENOTYPES) - set(seen))
    if absent:
        fail(f"这些卡还没签:{absent} —— 16 张必须齐,none 不作第 17 项")

    frozen = [make_card(**{**{f: cards[p][f] for f in CARD_FIELDS},
                           "no_mention": seen[p]["policy"]})
              for p in sorted(cards)]
    library = Library(frozen)
    if library.provisional():
        fail(f"冻结后仍有 PENDING:{library.provisional()}")

    definitions_sha256 = hashlib.sha256(json.dumps(
        {c["phenotype"]: c["sha256"] for c in frozen},
        sort_keys=True).encode()).hexdigest()
    pathlib.Path(args.target).write_text(json.dumps({
        "schema": "cards-v1.1",
        "approved": True,
        "hash_scheme": frozen[0]["hash_scheme"],
        "definitions_sha256": definitions_sha256,
        "source_sha256": source.get("source_sha256"),
        "signoff": {p: seen[p] for p in sorted(seen)},
        "cards": frozen,
    }, ensure_ascii=False, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    print(f"冻结 {len(frozen)} 张 → {args.target}")
    print(f"definitions_sha256={definitions_sha256[:16]} —— 写进 run_manifest,"
          "两条臂必须相同")
    return 0


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="mode", required=True)
    one = sub.add_parser("template", help="生成待签表")
    one.add_argument("cards")
    one.add_argument("target")
    two = sub.add_parser("freeze", help="按签核结果冻结卡包")
    two.add_argument("cards")
    two.add_argument("review")
    two.add_argument("target")
    args = ap.parse_args()
    try:
        return template(args) if args.mode == "template" else freeze(args)
    except DataError as err:
        print(f"拒绝:{err}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
