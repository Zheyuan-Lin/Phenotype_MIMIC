"""S7 校验与提交 —— 规范 §2.4「输出合同」。

**只校验结构、出处和权限,禁止查看正确答案。** 引文有效与结论正确是两件事:
`valid_quote_wrong_semantics` 那条引文能逐字定位、在视野内、唯一,所以终态是 POS,
哪怕语义上明显说反了。不能用引文通过率宣称语义正确。

校验次序固定(§2.4),先结构后出处最后政策。次序不是风格问题:`hidden_unit` 的
引文在 L0002 里逐字存在,但 L0002 不在视野内,所以必须先报 OUT_OF_VIEW 而不是
BAD_QUOTE —— 报后者会让人以为是模型抄错了字。

**尝试结果与终态分列**(审查 2026-12-18)。还有修正机会时 `final_state` 是 None,
只给错误码;没有机会了才写 FAIL,并把错误码留在 `error_code` 里。原先把错误码
直接当成终态返回,调度器和账本都不认,于是最后一次坏引文出不了表。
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

#: 证据列表必须为空的 basis —— 「未提及」却给得出引文是自相矛盾。
EMPTY_EVIDENCE_BASES = ("NO_MENTION",)

#: 提案允许的顶层字段。多出来的一律 SCHEMA:多余字段可能是越权字段。
PROPOSAL_FIELDS = {"label", "basis", "evidence"}

#: `no_mention` 政策的合法取值(§2.1)。`PENDING` 只能跑合成测试,
#: 不得作为正式评测 —— 由 definitions/scheduler 把关,这里只认它是个合法取值。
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


def locate_unique(unit, quote, raw):
    """定位并要求唯一 —— **S5 与 S7 共用同一个定位器**(§03.4)。

    返回 `(start, end)`;定位不到或不唯一都报错。多次出现要求扩展引文。
    """
    found = _locate(unit, quote, raw)
    if not found:
        fail(f"原句不在 {unit['id']} 内 —— 逐字匹配,含大小写")
    if len(found) > 1:
        fail(f"原句在 {unit['id']} 内出现 {len(found)} 次 —— 须扩展引文才能唯一定位")
    return found[0]


def _schema_error(proposal):
    """结构检查。**先验类型再取值** —— label 是列表时原先会抛 TypeError,
    让一条畸形的模型 JSON 把整批跑崩,而它本该是可修复的 SCHEMA。"""
    if not isinstance(proposal, dict):
        return True
    if set(proposal) != PROPOSAL_FIELDS:
        return True
    label, basis = proposal["label"], proposal["basis"]
    if not isinstance(label, str) or not isinstance(basis, str):
        return True
    if (label, basis) not in BASIS_RULES:
        return True
    evidence = proposal["evidence"]
    if not isinstance(evidence, list):
        return True
    for item in evidence:
        if not isinstance(item, dict) or set(item) != {"unit", "quote"}:
            return True
        if not isinstance(item["unit"], str) or not isinstance(item["quote"], str):
            return True
        if not item["quote"].strip():      # 纯空白引文能匹配上任何空白,不算定位
            return True
    if basis in EMPTY_EVIDENCE_BASES and evidence:
        return True
    return False


def validate(proposal, raw, visible_ids, no_mention="NEG", verified_ids=None):
    """返回 `(final_state, error_code, evidence_spans)`。

    `final_state` 是 POS / NEG / UNKNOWN,或结构不合格时的 FAIL。
    `error_code` 通过时为 None,否则是七个合同错误码之一。

    Args:
        visible_ids: 工具**实际展示过**的单元。引文必须落在其中。
        verified_ids: 确认发给模型且未截断的单元。`NO_MENTION` 的覆盖前提看它 ——
            未知截断状态不得计为已读(§03.3),所以默认 None 意味着"覆盖未知",
            此时 `NO_MENTION` 一律 PARTIAL_ABSENCE。
    """
    if no_mention not in NO_MENTION_POLICIES:
        fail(f"未提及政策非法:{no_mention!r},只允许 {list(NO_MENTION_POLICIES)}")

    # ---- 1. JSON、字段、标签与 basis 组合 ----
    if _schema_error(proposal):
        return "FAIL", "SCHEMA", []
    label, basis = proposal["label"], proposal["basis"]
    evidence = proposal["evidence"]

    # ---- 2. 最低证据数 ----
    if len(evidence) < BASIS_RULES[label, basis]:
        return "FAIL", "MISSING_EVIDENCE", []

    # ---- 3. 可见性 ----
    by_id = {u["id"]: u for u in units(raw)}
    visible = {i for i in visible_ids if i in by_id}     # 集合:重复 id 不算多读
    verified = {i for i in (verified_ids or ()) if i in by_id}
    # §03.3 第 4 条:「终态引用必须来自父任务核实过的原文」。展示过还不够 ——
    # 引一行却无法证明它真的发给了模型,事后就无从复查(审查 2026-12-18)。
    citable = visible & verified
    if any(item["unit"] not in citable for item in evidence):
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
    if basis == "CONFLICT" and len(set(spans)) < 2:
        return "FAIL", "MISSING_EVIDENCE", []

    # ---- 6. 未提及政策;7. 覆盖 ----
    if basis == "NO_MENTION":
        if no_mention != label:
            return "FAIL", "POLICY", []
        # 「已读完整原文」是 NO_MENTION 的前提,按**精确集合**比,且比的是
        # `verified` 不是 `included`:展示过不等于确认发给模型且未截断(§03.3)。
        # 覆盖未知(verified_ids=None)时一律当作未读全 —— 空集合永远不是 FULL。
        if not by_id or verified != set(by_id):
            return "FAIL", "PARTIAL_ABSENCE", []

    return label, None, spans


def submit(proposal, raw, visible_ids, no_mention="NEG", repairable=True,
           verified_ids=None):
    """S7 的提交闸门。返回尝试结果,**不自己写终态**。

    | 情况 | final_state | error_code | 终态行数 |
    |---|---|---|---|
    | 首次不合格,尚可修复 | None | 对应错误码 | 0 |
    | 合格 | POS / NEG / UNKNOWN | None | 1 |
    | 最后一次仍不合格 | FAIL | 对应错误码 | 1 |

    `outcome` 是「这一步该报什么」:还能修时报错误码,终结时报终态。可信执行器
    据 `terminal` 决定是否调 `Scheduler.commit`。
    """
    state, code, spans = validate(proposal, raw, visible_ids, no_mention,
                                  verified_ids=verified_ids)
    # 模型**提了什么标签**,与它合不合格无关。结构被拒时标签仍可能读得出来 ——
    # 拿它来区分「改格式」和「重新判断」(审查 2026-12-19)。
    label = proposal.get("label") if isinstance(proposal, dict) else None
    if not isinstance(label, str):
        label = None
    if code is None:
        return {"final_state": state, "outcome": state, "error_code": None,
                "evidence": spans, "terminal": True, "proposed_label": label}
    if repairable:
        return {"final_state": None, "outcome": code, "error_code": code,
                "evidence": [], "terminal": False, "proposed_label": label}
    return {"final_state": "FAIL", "outcome": "FAIL", "error_code": code,
            "evidence": [], "terminal": True, "proposed_label": label}
