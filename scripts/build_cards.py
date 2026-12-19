#!/usr/bin/env python3
"""把 MIPA 定义卡的散文稿转成 16 张机器可读的定义卡。

    python3 scripts/build_cards.py docs/MIPA_Definition_Cards_EN.md cards.json

这一环原先是断的:卡的**正文**只以散文形式存在于审阅稿里,
`EvoPheno_Design_v1.1/templates/definitions.json` 是一张 16 行全 null 的空壳,
运行时因此没有任何卡可读,测试只能临时造合成卡。本脚本填上这一环。

**只搬字,不加字。** 四个字段逐字取自 `### NN · 名称 (`phenotype`)` 小节的
标题问句、Positive rule、Insufficient alone 和 Time window。"Reviewer notes only"
以下的内容**一概不取** —— 合成例句、复核问题和来源链接按该稿自己的要求不得进
zero-shot 提示。

`no_mention` 按散文稿写明的默认取 `NEG` —— 「全文已核实、目标未出现时判阴性」。
其中"已核实"由 `validate.py` 另行强制:覆盖未确认时一律 `PARTIAL_ABSENCE`,
所以这张卡上的 `NEG` 不等于"没搜到就算阴性"。

本项目没有第二位复核者,所以**不设签核环节**。政策是代码里的默认值,
不是被人复核过的决定 —— 这一点如实记在卡的 `source` 里,别在报告里说成已批准。
"""

import argparse
import json
import pathlib
import re
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent))

from evopheno.contract import PHENOTYPES, DataError, fail          # noqa: E402
from evopheno.skills.definitions import make_card                  # noqa: E402

#: 卡小节的标题:`### 02 · Prior venous thromboembolism (\`vte_past\`)`
HEADING = re.compile(r"^###\s+(\d{2})\s+·\s+(.+?)\s+\(`([a-z0-9_]+)`\)\s*$")

#: 小节内的条目:`- **Positive rule** — ...`
BULLET = re.compile(r"^-\s+\*\*(.+?)\*\*\s+[—-]\s+(.+?)\s*$")

#: 条目名 → 卡字段。审阅稿的三项恰好对应 §03.1 的纳入、排除与时间窗。
FIELDS = {"Positive rule": "inclusion",
          "Insufficient alone": "exclusion",
          "Time window": "time_window"}


def parse(text):
    """散文稿 → [(序号, phenotype, 字段字典)]。缺字段、重复或越界都硬失败。"""
    # "Reviewer notes only" 之后是复核者材料,不进卡 —— 在这里一刀切掉,
    # 而不是逐条过滤:那一段里也有 `### NN ·` 标题,会被当成第二份卡。
    head, _, _ = text.partition("\n## Reviewer notes only")
    cards, current = [], None
    for line in head.splitlines():
        found = HEADING.match(line)
        if found:
            number, title, phenotype = found.groups()
            if phenotype not in PHENOTYPES:
                fail(f"第 {number} 张卡的表型名 {phenotype!r} 不在 16 项之内")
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
                    fail(f"{current['phenotype']} 的 {name} 出现了两次")
                current[FIELDS[name]] = body
        elif line.strip() and not current["definition_text"]:
            # 标题下的第一句就是这张卡要回答的问题,拿它当 definition_text。
            current["definition_text"] = line.strip()
    return cards


def convert(path, *, revision, args):
    text = pathlib.Path(path).read_text(encoding="utf-8")
    parsed = parse(text)
    seen = [c["phenotype"] for c in parsed]
    if len(set(seen)) != len(seen):
        fail(f"散文稿里有重复的表型:{sorted(p for p in seen if seen.count(p) > 1)}")
    absent = sorted(set(PHENOTYPES) - set(seen))
    if absent:
        fail(f"散文稿里缺这些表型的卡:{absent} —— 16 张必须齐")

    out = []
    for card in sorted(parsed, key=lambda c: c["_number"]):
        empty = [f for f in ("definition_text", "inclusion", "exclusion",
                             "time_window") if not card.get(f)]
        if empty:
            fail(f"{card['phenotype']} 缺字段 {empty}")
        out.append(make_card(
            phenotype=card["phenotype"],
            definition_text=card["definition_text"],
            inclusion=card["inclusion"],
            exclusion=card["exclusion"],
            time_window=card["time_window"],
            no_mention=args.no_mention,
            # 政策的来源写进 source,所以"这是默认值还是复核结论"在卡上看得见。
            source=f"MIPA_Definition_Cards_EN.md · {card['_number']} "
                   f"{card['_title']} · no_mention={args.no_mention}(稿件默认,未经复核)",
            revision=revision))
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("source", help="MIPA_Definition_Cards_EN.md")
    ap.add_argument("target", help="写出的卡文件(JSON)")
    ap.add_argument("--revision", default="EN-draft-2026-12-19",
                    help="卡版本号,进 run_manifest")
    ap.add_argument("--no-mention", default="NEG", choices=("NEG", "UNKNOWN"),
                    dest="no_mention",
                    help="未提及政策。NEG 是散文稿写明的默认;改成 UNKNOWN 会"
                         "整体抬高拒答率,要在 run_manifest 里看得见")
    args = ap.parse_args()

    try:
        cards = convert(args.source, revision=args.revision, args=args)
    except DataError as err:
        print(f"拒绝:{err}", file=sys.stderr)
        return 1

    blob = {"schema": "cards-v1.1",
            # 没有复核环节,所以不声称"已批准" —— 只记政策是哪个。
            "no_mention_policy": args.no_mention,
            "reviewed": False,
            "hash_scheme": cards[0]["hash_scheme"],
            "definitions_sha256": __import__("hashlib").sha256(
                json.dumps({c["phenotype"]: c["sha256"] for c in cards},
                           sort_keys=True).encode()).hexdigest(),
            "source_sha256": __import__("hashlib").sha256(
                pathlib.Path(args.source).read_bytes()).hexdigest(),
            "cards": cards}
    pathlib.Path(args.target).write_text(
        json.dumps(blob, ensure_ascii=False, indent=1, sort_keys=True) + "\n",
        encoding="utf-8")
    print(f"写出 {len(cards)} 张卡 → {args.target}")
    print(f"no_mention={args.no_mention}(稿件默认,未经复核);"
          f"definitions_sha256={blob['definitions_sha256'][:16]}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
