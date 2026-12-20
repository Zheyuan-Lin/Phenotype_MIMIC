"""S10 定义核对的冻结条件集 —— criteria-v2。

每张卡恰好三部分:Positive rule / Insufficient alone / Time window。条件集就是这三段
**整段原文**,不切分、不改写、不加阈值:

    <表型>.I  positive_rule       完整阳性规则;卡里的 and / or 原样保留,由模型读
    <表型>.L  insufficient_alone  单独不足以证明阳性的线索;**不是否决,也不单独推出阴性**
    <表型>.T  time_window         证据适用的时间范围

为什么不切分:人工把一句规则拆成 ALL/ANY 的若干片段,逐字核对只能证明“片段出自
卡”,证明不了“拆法对”—— 拆的时候会丢修饰语(PE 丢掉 active)、把局部限制写成全局
排除。整段原文没有解释空间,也就不需要签核。程序也不复算阈值:阈值写在卡里,模型读。
"""

import hashlib
import json

from ..core import PHENOTYPES, fail

SCHEMA = "criteria-v2"

#: kind → 卡字段。顺序即条件在输出里的顺序。
KINDS = {"positive_rule": "inclusion",
         "insufficient_alone": "exclusion",
         "time_window": "time_window"}
_TAGS = {"positive_rule": "I", "insufficient_alone": "L", "time_window": "T"}

#: 模型给每条条件挂的状态。`unresolved` 是默认值:没有证据 ≠ 不满足。
CLAIM_STATUSES = ("met", "not_met", "unresolved")


def derive(library):
    """定义库 → 条件集对象。纯机械:每张卡三条,每条是对应字段的整段原文。"""
    phenotypes = {}
    for phenotype in PHENOTYPES:
        card = library.read(phenotype)
        phenotypes[phenotype] = {"criteria": [
            {"id": f"{phenotype}.{_TAGS[kind]}", "kind": kind, "text": card[field]}
            for kind, field in KINDS.items()]}
    return {"schema": SCHEMA, "phenotypes": phenotypes}


def load(blob, library):
    """条件集 × 定义库 → `{"schema", "digest", "phenotypes"}`,或 DataError。

    每个表型必须恰好 I/L/T 各一条,`text` 必须**等于**该卡对应字段的整段原文。
    """
    if not isinstance(blob, dict):
        fail(f"条件集必须是对象,收到 {type(blob).__name__}")
    if blob.get("schema") != SCHEMA:
        fail(f"条件集 schema 为 {blob.get('schema')!r},当前只认 {SCHEMA!r}")
    entries = blob.get("phenotypes")
    if not isinstance(entries, dict):
        fail("条件集缺 phenotypes 映射")
    if set(entries) != set(PHENOTYPES):
        fail(f"条件集的表型应为 16 项,缺 {sorted(set(PHENOTYPES) - set(entries))},"
             f"多 {sorted(set(entries) - set(PHENOTYPES))}")

    out = {}
    for phenotype in PHENOTYPES:
        items = (entries[phenotype] or {}).get("criteria")
        if not isinstance(items, list):
            fail(f"{phenotype} 缺 criteria 列表")
        card = library.read(phenotype)
        kinds = [i.get("kind") if isinstance(i, dict) else None for i in items]
        if sorted(kinds, key=str) != sorted(KINDS):
            fail(f"{phenotype} 应恰好各有一条 {sorted(KINDS)},收到 {kinds}")
        criteria = []
        for item in sorted(items, key=lambda i: list(KINDS).index(i["kind"])):
            if set(item) != {"id", "kind", "text"}:
                fail(f"{phenotype} 的条件字段应为 id/kind/text,收到 {sorted(item)}")
            want_id = f"{phenotype}.{_TAGS[item['kind']]}"
            if item["id"] != want_id:
                fail(f"{phenotype} 的 {item['kind']} 条件 id 应为 {want_id}")
            source = card[KINDS[item["kind"]]]
            if item["text"] != source:
                fail(f"{item['id']} 的 text 与卡的 {KINDS[item['kind']]} 整段原文不等 —— "
                     "条件只能是整段原文,不能切分或改写")
            criteria.append(dict(item))
        out[phenotype] = {"criteria": criteria, "revision": card["revision"],
                          "card_sha256": card["sha256"]}
    return {"schema": SCHEMA, "digest": digest(blob), "phenotypes": out}


def digest(blob):
    """条件集的版本摘要,只摘 `schema` 与 `phenotypes`。"""
    payload = json.dumps({"schema": blob.get("schema"),
                          "phenotypes": blob.get("phenotypes")},
                         sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()
