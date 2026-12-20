"""技能登记表 —— 每项技能是一个普通函数 `(task, args) -> observation`(docs 04)。

新增技能只改这里和它自己的测试:写清输入、输出、失败方式,以及预期纠正的错误
和可能引入的误判(docs 01)。技能**从不给标签**;无命中只表示本次未找到。
"""

import dataclasses

from ..core import fail
from . import criteria as _criteria
from . import discovery as _discovery
from . import events as _events
from . import text as _text

MAX_LINES = 40
MAX_CONCEPTS = 12


@dataclasses.dataclass(frozen=True)
class Tool:
    name: str
    #: 给模型看的参数说明。
    args: dict
    purpose: str
    #: 预期纠正的错误 / 可能引入的误判。只进文档与 run.json,不进提示。
    corrects: str
    risks: str
    run: callable

    def spec(self):
        return {"name": self.name, "purpose": self.purpose, "args": self.args}


def _lines(task, ids):
    units = {u["id"]: u["text"] for u in task.units}
    return [{"line": i, "text": units[i]} for i in ids]


def _list_arg(args, name, *, limit=None):
    value = args.get(name)
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, list) or not value:
        fail(f"{name} must be a non-empty array")
    if limit and len(value) > limit:
        fail(f"{name} takes at most {limit} items")
    return value


def search_note(task, args):
    queries = _list_arg(args, "queries", limit=MAX_CONCEPTS)
    hits = _text.search(task.note, queries)
    ids = list(dict.fromkeys(h[0] for h in hits))
    return {"lines": _lines(task, ids[:MAX_LINES]), "matched_lines": len(ids),
            "note": "no match means not found by this search, not absent"}


def read_context(task, args):
    radius = args.get("radius", 2)
    if isinstance(radius, bool) or not isinstance(radius, int) or not 0 <= radius <= 10:
        fail("radius must be an integer between 0 and 10")
    return {"lines": _lines(task, _text.context(task.note, args["anchor"], radius))}


def discover_evidence(task, args):
    """S8:按模型给的说法铺正字法变体、全文搜索、按章节分组、抽出数值。"""
    concepts = _list_arg(args, "concepts", limit=MAX_CONCEPTS)
    sections = _text.sections(task.note)
    units = {u["id"]: u for u in task.units}
    asked, hit_ids = [], []
    for concept in concepts:
        forms, truncated = _discovery.variants(concept)
        asked.append({"concept": concept, "variants": forms, "truncated": truncated})
        hit_ids += [h[0] for h in _text.search(task.note, forms)]
    ordered = [u for u in units if u in set(hit_ids)]
    grouped = {}
    for line in ordered[:MAX_LINES]:
        grouped.setdefault(sections.get(line, ""), []).append(
            {"line": line, "text": units[line]["text"],
             "numbers": _discovery.numbers(units[line]["text"])})
    return {"concepts": asked, "sections": grouped, "matched_lines": len(ordered),
            "note": "no match means not found by this search, not absent"}


def analyze_events(task, args):
    """S9:把模型给的事件归属绑定到原文行。矛盾事件并列,不合并、不裁决。"""
    items = [_events.check(i) for i in _list_arg(args, "items", limit=MAX_LINES)]
    units = {u["id"]: u["text"] for u in task.units}
    for item in items:
        if item["line"] not in units:
            fail(f"line {item['line']!r} does not exist")
        item["text"] = units[item["line"]]
    return {"events": items}


def verify_criteria(task, args):
    """S10:把模型的认领挂到本卡的三段原文上(阳性规则 / 单独不足 / 时间窗)。

    程序只做归档与冲突标记,不判满足与否,也不给标签。同一条件既被认领 met 又被
    认领 not_met 时,两边证据都保留,状态记 unresolved 并标 conflict。
    """
    if not task.criteria:
        fail("no frozen criteria for this phenotype")
    known = {c["id"]: c for c in task.criteria["criteria"]}
    units = {u["id"] for u in task.units}
    claims = {}
    for claim in args.get("claims") or ():
        if not isinstance(claim, dict):
            fail("each claim must be an object")
        cid = claim.get("criterion_id")
        if cid not in known:
            fail(f"unknown criterion {cid!r}; choose from {sorted(known)}")
        status = claim.get("status")
        if status not in _criteria.CLAIM_STATUSES:
            fail(f"status must be one of {list(_criteria.CLAIM_STATUSES)}")
        lines = claim.get("lines") or []
        if not isinstance(lines, list):
            fail("lines must be an array of line ids")
        bad = [line for line in lines if line not in units]
        if bad:
            fail(f"lines do not exist: {bad[:5]}")
        claims.setdefault(cid, {}).setdefault(status, [])
        claims[cid][status] += [line for line in lines if line not in claims[cid][status]]
    rows = []
    for c in task.criteria["criteria"]:
        by_status = claims.get(c["id"], {})
        conflict = "met" in by_status and "not_met" in by_status
        decided = [s for s in ("met", "not_met") if s in by_status]
        status = decided[0] if len(decided) == 1 else "unresolved"
        rows.append({"criterion_id": c["id"], "kind": c["kind"], "text": c["text"],
                     "status": status, "conflict": conflict,
                     "lines": {s: by_status[s] for s in by_status}})
    return {"criteria": rows,
            "note": "insufficient_alone limits what a single clue proves; it never "
                    "decides the label. unresolved means no evidence yet, not refuted. "
                    "The label is yours."}


TOOLS = {t.name: t for t in (
    Tool("search_note", {"queries": "array of literal terms (case-insensitive)"},
         "Find lines containing literal terms.",
         corrects="漏读长文中的关键句", risks="命中不等于阳性;无命中被误读为阴性",
         run=search_note),
    Tool("read_context", {"anchor": "line id", "radius": "lines on each side, 0-10"},
         "Re-read the lines around one line.",
         corrects="脱离上下文的否定或主体误读", risks="无", run=read_context),
    Tool("discover_evidence", {"concepts": "array of surface forms to look for, at most 12"},
         "S8: search spelling variants of your terms across the note, grouped by "
         "section, with numbers and units on each line.",
         corrects="同义词、缩写或其他章节中遗漏的线索",
         risks="缩写多义导致误报;无命中被当作排除", run=discover_evidence),
    Tool("analyze_events",
         {"items": "array of {line, event, subject, temporality, assertion, status}; "
                   "subject: patient|family|unknown; temporality: historical|admission|"
                   "during_stay|unknown; assertion: confirmed|negated|suspected|"
                   "conditional|unknown; status: active|resolved|recurrent|unknown"},
         "S9: bind each event to its line with subject, time, negation and status.",
         corrects="既往与本次、患者与亲属、否定与疑似的混淆",
         risks="模型填错属性后被当作已核实", run=analyze_events),
    Tool("verify_criteria",
         {"claims": "array of {criterion_id, status: met|not_met|unresolved, lines}; "
                    "omit to read the criteria"},
         "S10: check your evidence against this definition's positive rule, "
         "insufficient-alone limits and time window.",
         corrects="把单独不足的线索当成证据;窗口外证据;复合规则只满足一半",
         risks="模型把复合规则误认领为 met", run=verify_criteria),
)}
