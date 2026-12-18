"""S1 定义卡与定义库 —— 规范 §2.1。

**定义只读。** 不得根据 Build 的错误修改官方目标;原定义录错就单独升版并重跑
可比基线,不在原版上改。所以卡的哈希由字段内容算出并在读取时核对 ——
名称、字段或哈希不符即停止该配置(S1)。

`none` 不作为第 17 项。本文件不预装任何临床顺序("先找药,再看病史"之类):
那属于**学习出来的技能**,要另记人工技能版本,与基础层分开版本化(§2.2)。
"""

import hashlib

from ..contract import PHENOTYPES, fail
from .validate import NO_MENTION_POLICIES

#: §2.1 定义卡的必填字段。`sha256` 由其余字段算出,不由作者填。
CARD_FIELDS = ("phenotype", "definition_text", "inclusion", "exclusion",
               "time_window", "no_mention", "source", "revision")


def card_digest(card):
    """按字段内容算卡的指纹。字段顺序固定,所以同一张卡在任何机器上同一个值。"""
    payload = "\x1f".join(f"{f}\x1e{card[f]}" for f in CARD_FIELDS)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def make_card(**fields):
    """校验并封一张定义卡。"""
    missing = [f for f in CARD_FIELDS if f not in fields]
    if missing:
        fail(f"定义卡缺字段 {missing}")
    extra = sorted(set(fields) - set(CARD_FIELDS) - {"sha256"})
    if extra:
        fail(f"定义卡含未知字段 {extra}")
    if fields["phenotype"] not in PHENOTYPES:
        fail(f"表型名 {fields['phenotype']!r} 不在 16 项之内")
    if fields["no_mention"] not in NO_MENTION_POLICIES:
        fail(f"未提及规则非法:{fields['no_mention']!r},"
             f"只允许 {list(NO_MENTION_POLICIES)}")
    for field in ("definition_text", "source", "revision"):
        if not str(fields[field]).strip():
            fail(f"定义卡的 {field} 不能为空")
    card = {f: fields[f] for f in CARD_FIELDS}
    digest = card_digest(card)
    if "sha256" in fields and fields["sha256"] != digest:
        fail(f"定义卡 {card['phenotype']} 的哈希不符:声明 {fields['sha256']!r},"
             f"实算 {digest!r} —— 停止该配置")
    return {**card, "sha256": digest}


class Library:
    """定义库。只读:没有任何修改接口。"""

    def __init__(self, cards):
        self._cards = {}
        for card in cards:
            made = card if card.get("sha256") else make_card(**card)
            made = make_card(**made)
            if made["phenotype"] in self._cards:
                fail(f"定义库中 {made['phenotype']} 重复")
            self._cards[made["phenotype"]] = made

    def read(self, phenotype):
        """S1 `read_definition` —— 当前表型 → 只读定义卡及版本。"""
        if phenotype not in self._cards:
            fail(f"定义库里没有 {phenotype!r}")
        return dict(self._cards[phenotype])          # 副本,调用方改不到库

    def revisions(self):
        """表型 → (revision, sha256)。写进 run_manifest 的定义版本。"""
        return {p: (c["revision"], c["sha256"]) for p, c in self._cards.items()}

    def covers(self, scope):
        absent = sorted(set(scope) - set(self._cards))
        if absent:
            fail(f"定义库缺这些表型的卡:{absent}")
        return True
