"""S1 定义卡与定义库 —— 规范 §2.1。

**定义只读。** 不得根据 Build 的错误修改官方目标;原定义录错就单独升版并重跑
可比基线,不在原版上改。所以卡的哈希由字段内容算出并在读取时核对 ——
名称、字段或哈希不符即停止该配置(S1)。

`none` 不作为第 17 项。本文件不预装任何临床顺序("先找药,再看病史"之类):
那属于**学习出来的技能**,要另记人工技能版本,与基础层分开版本化(§2.2)。
"""

import hashlib
import json

from ..core import PHENOTYPES, fail

#: 未提及时的二元规则。v3 只有二元标签,所以唯一合法值是 NEG(= 0)。
NO_MENTION_POLICIES = ("NEG",)


#: §2.1 定义卡的必填字段。`sha256` 由其余字段算出,不由作者填。
CARD_FIELDS = ("phenotype", "definition_text", "inclusion", "exclusion",
               "time_window", "no_mention", "source", "revision")


#: 摘要算法版本(§03.1)。旧的分隔符版**已停用**,不混验 —— 同一张卡在两种算法
#: 下得到不同的值,混用会让"摘要对得上"失去意义。
HASH_SCHEME = "json-utf8-sorted-compact-v1"


def card_digest(card, scheme=HASH_SCHEME):
    """除 sha256 外八字段的规范 JSON 摘要。

    §03.1:UTF-8、键名排序、无额外空白、保留 Unicode。字段全是字符串,所以
    序列化没有歧义 —— 这正是只收字符串的理由之一。
    """
    if scheme != HASH_SCHEME:
        fail(f"摘要算法 {scheme!r} 已停用,当前只认 {HASH_SCHEME!r} —— 不混验")
    payload = json.dumps({f: card[f] for f in CARD_FIELDS},
                         sort_keys=True, separators=(",", ":"),
                         ensure_ascii=False)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def make_card(**fields):
    """校验并封一张定义卡。"""
    missing = [f for f in CARD_FIELDS if f not in fields]
    if missing:
        fail(f"定义卡缺字段 {missing}")
    extra = sorted(set(fields) - set(CARD_FIELDS) - {"sha256", "hash_scheme"})
    if extra:
        fail(f"定义卡含未知字段 {extra}")
    if fields["phenotype"] not in PHENOTYPES:
        fail(f"表型名 {fields['phenotype']!r} 不在 16 项之内")
    if fields["no_mention"] not in NO_MENTION_POLICIES:
        fail(f"未提及规则非法:{fields['no_mention']!r},"
             f"只允许 {list(NO_MENTION_POLICIES)}")
    # **只收字符串。** 原先用 str(fields[field]).strip() 判空,于是 None 变成
    # "None" 而通过(审查 2026-12-18);而可变序列还会在浅拷贝出库后被 append 改掉,
    # 摘要却不跟着变。收紧成字符串,这两类问题一起消失,序列化也不需要规则。
    for field in CARD_FIELDS:
        if not isinstance(fields[field], str):
            fail(f"定义卡的 {field} 必须是字符串,收到 "
                 f"{type(fields[field]).__name__} —— 可变序列出库后会被改,"
                 "而摘要不会跟着变")
    # 条件字段也不许空白(§03.1「若来源明确无特殊限制,显式记录依据」)——
    # 空白读起来像"没有限制",实际是"还没填"。
    for field in ("definition_text", "source", "revision", "inclusion",
                  "exclusion", "time_window"):
        if not fields[field].strip():
            fail(f"定义卡的 {field} 不能为空白 —— 确无限制就显式写明依据,"
                 "不要留空")
    scheme = fields.get("hash_scheme", HASH_SCHEME)
    card = {f: fields[f] for f in CARD_FIELDS}
    digest = card_digest(card, scheme)
    if "sha256" in fields and fields["sha256"] != digest:
        fail(f"定义卡 {card['phenotype']} 的哈希不符:声明 {fields['sha256']!r},"
             f"实算 {digest!r} —— 停止该配置")
    return {**card, "sha256": digest, "hash_scheme": scheme}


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
        """S1 `read_definition` —— 当前表型 → 只读定义卡及版本。

        序列字段是元组,所以拿到手也改不动;摘要每次重算并比对,改过就报错。
        """
        if phenotype not in self._cards:
            fail(f"定义库里没有 {phenotype!r}")
        card = dict(self._cards[phenotype])
        if card_digest(card, card.get("hash_scheme", HASH_SCHEME)) != card["sha256"]:
            fail(f"定义卡 {phenotype} 的摘要与内容不符 —— 停止该配置")
        return card

    def revisions(self):
        """表型 → (revision, sha256)。写进 run_manifest 的定义版本。"""
        return {p: (c["revision"], c["sha256"]) for p, c in self._cards.items()}

    def covers(self, scope):
        absent = sorted(set(scope) - set(self._cards))
        if absent:
            fail(f"定义库缺这些表型的卡:{absent}")
        return True

    def digest(self):
        """整套卡的版本摘要,写进 run.json。"""
        blob = json.dumps(self.revisions(), sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:16]


def load_library(path):
    blob = json.loads(open(path, encoding="utf-8").read())
    return Library(blob["cards"] if isinstance(blob, dict) else blob)
