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

`no_mention` 一律写 PENDING。它不是能从文稿里读出来的东西:审阅稿把 16 张卡的
未提及政策全部标为 PENDING,要两位复核者逐卡签核(验收项 Z03)。**本脚本不代签。**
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


def convert(path, *, revision):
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
            # **不代签。** 审阅稿把 16 张的未提及政策全标 PENDING;
            # 要两位复核者逐卡签核才能换掉(Z03)。
            no_mention="PENDING",
            source=f"MIPA_Definition_Cards_EN.md · {card['_number']} {card['_title']}",
            revision=revision))
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("source", help="MIPA_Definition_Cards_EN.md")
    ap.add_argument("target", help="写出的卡文件(JSON)")
    ap.add_argument("--revision", default="EN-draft-2026-12-19",
                    help="卡版本号,进 run_manifest")
    args = ap.parse_args()

    try:
        cards = convert(args.source, revision=args.revision)
    except DataError as err:
        print(f"拒绝:{err}", file=sys.stderr)
        return 1

    pending = [c["phenotype"] for c in cards if c["no_mention"] == "PENDING"]
    blob = {"schema": "cards-v1.1",
            # 16 张全是 PENDING,所以这份**不是**已批准的卡集。
            "approved": not pending,
            "hash_scheme": cards[0]["hash_scheme"],
            "source_sha256": __import__("hashlib").sha256(
                pathlib.Path(args.source).read_bytes()).hexdigest(),
            "cards": cards}
    pathlib.Path(args.target).write_text(
        json.dumps(blob, ensure_ascii=False, indent=1, sort_keys=True) + "\n",
        encoding="utf-8")
    print(f"写出 {len(cards)} 张卡 → {args.target}")
    print(f"approved={blob['approved']};{len(pending)} 张的未提及政策仍为 PENDING "
          f"—— 正式运行前需两位复核者逐卡签核(Z03)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
