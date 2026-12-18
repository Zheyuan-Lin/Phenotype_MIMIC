"""S7 校验与提交 —— 规范 §2.4「输出合同」。

**只校验结构、出处和权限,禁止查看正确答案。** 引文有效与结论正确是两件事:
`valid_quote_wrong_semantics` 那条引文能逐字定位、在视野内、唯一,所以终态是 POS,
哪怕语义上明显说反了。证据存在与结论正确分开报告 —— 不能用引文通过率宣称语义
正确,也不能让另一个模型替代人工金标。

校验次序固定(§2.4),先结构后出处最后政策。次序不是风格问题:`hidden_unit` 的
引文在 L0002 里逐字存在,但 L0002 不在视野内,所以必须先报 OUT_OF_VIEW 而不是
BAD_QUOTE —— 报后者会让人以为是模型抄错了字。
"""

from ..contract import fail
from .text import units

#: (label, basis) -> 最低可定位证据数。表外的组合一律 SCHEMA。
BASIS_RULES = {
    ("POS", "SUPPORT"): 1,
    ("NEG", "EXCLUDE"): 1,
    ("NEG", "NO_MENTION"): 0,
    ("UNKNOWN", "CONFLICT"): 2,
    ("UNKNOWN", "INSUFFICIENT"): 0,
}

#: `no_mention` 政策的合法取值(§2.1)。待核对时可跑合成测试,禁止作为正式评测。
NO_MENTION_POLICIES = ("NEG", "UNKNOWN", "PENDING")


def _locate(unit, quote, raw):
    """引文在该单元内的全部字节区间。逐字匹配,**含大小写**。"""
    blob = raw.encode("utf-8")
    needle = quote.encode("utf-8")
    hay = blob[unit["start"]:unit["end"]]
    spans, at = [], 0
    while True:
        found = hay.find(needle, at)
        if found < 0:
            return spans
        spans.append((unit["start"] + found, unit["start"] + found + len(needle)))
        at = found + 1          # 重叠也算 —— 唯一性要看全部出现位置


def validate(proposal, raw, visible_ids, no_mention="NEG"):
    """返回 `(final_state, error_code, evidence_spans)`。

    `final_state` 是 POS / NEG / UNKNOWN,或结构不合格时的 FAIL。
    `error_code` 通过时为 None,否则是 §2.4 的七个合同错误码之一。

    Args:
        proposal: 模型提案,含 `label`、`basis`、`evidence`。
        raw: 原文,唯一坐标系。
        visible_ids: 本任务**实际可见**的单元。证据必须落在其中。
        no_mention: 定义卡的未提及规则。
    """
    if no_mention not in NO_MENTION_POLICIES:
        fail(f"未提及政策非法:{no_mention!r},只允许 {list(NO_MENTION_POLICIES)}")

    # ---- 1. JSON、字段、标签与 basis 组合 ----
    if not isinstance(proposal, dict):
        return "FAIL", "SCHEMA", []
    label, basis = proposal.get("label"), proposal.get("basis")
    evidence = proposal.get("evidence")
    if (label, basis) not in BASIS_RULES or not isinstance(evidence, list):
        return "FAIL", "SCHEMA", []
    for item in evidence:
        if not isinstance(item, dict) or set(item) != {"unit", "quote"}:
            return "FAIL", "SCHEMA", []
        if not isinstance(item["quote"], str) or not item["quote"]:
            return "FAIL", "SCHEMA", []

    # ---- 2. 最低证据数 ----
    if len(evidence) < BASIS_RULES[label, basis]:
        return "FAIL", "MISSING_EVIDENCE", []

    # ---- 3. 可见性 ----
    by_id = {u["id"]: u for u in units(raw)}
    visible = [i for i in visible_ids if i in by_id]
    if any(item["unit"] not in visible for item in evidence):
        return "FAIL", "OUT_OF_VIEW", []

    # ---- 4. 原句逐字一致;5. 唯一定位 ----
    spans = []
    for item in evidence:
        found = _locate(by_id[item["unit"]], item["quote"], raw)
        if not found:
            return "FAIL", "BAD_QUOTE", []
        if len(found) > 1:
            # 重复短语须扩展引文才能唯一定位(§2.4)
            return "FAIL", "AMBIGUOUS_QUOTE", []
        spans.append((item["unit"], *found[0]))

    # CONFLICT 要「两处**不同**的可定位证据」—— 同一处写两遍不算两处
    if basis == "CONFLICT" and len({s for s in spans}) < 2:
        return "FAIL", "MISSING_EVIDENCE", []

    # ---- 6. 未提及政策;7. 覆盖 ----
    if basis == "NO_MENTION":
        if no_mention != label:
            return "FAIL", "POLICY", []
        # 「已读完整原文」是 NO_MENTION 的前提。只读了一部分就报缺失,
        # 与"读完了确实没有"是两回事,所以单列 PARTIAL_ABSENCE 而不是算阴性。
        if len(visible) != len(by_id):
            return "FAIL", "PARTIAL_ABSENCE", []

    return label, None, spans


def submit(proposal, raw, visible_ids, no_mention="NEG", repairable=True):
    """S7 的提交闸门。

    合同错误在还有修正机会时**返回给 Agent**(§2.4),没有机会了才落 FAIL。
    失败的中间提案只是事件,只有终止时才写 FAIL。
    """
    state, code, spans = validate(proposal, raw, visible_ids, no_mention)
    if code is None:
        return {"outcome": state, "error_code": None, "evidence": spans,
                "terminal": True}
    return {"outcome": code, "error_code": code, "evidence": [],
            "terminal": not repairable}
