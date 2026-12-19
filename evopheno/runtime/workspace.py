"""当前任务工作区 —— 规范 v1.1 §01.2、§03.2、§03.3、§05.1。

一个工作区只装**一份小结**和**一个表型定义**。不透明文书键进来,只读视图和原文
索引出去。即使同一患者也**不读取其他住院** —— 工作区里根本没有别的文书,所以
"不借其他住院补证据"不是纪律而是结构。

**工作区按任务销毁。** close() 之后任何调用都报错,不会有上一条任务的草稿、提示
历史或工具返回留下来被下一条复用。

三种范围分别记(§03.3 第 3 条):

* `retrieved` —— 搜到的位置。**搜索命中不算阅读。**
* `included` —— 工具实际展示过的单元。
* `verified` —— 确认发给模型**且未被截断**的区间,由网关在模板渲染与上下文校验
  之后回填。**未知截断状态不得计为 verified**,所以它只能由网关写,工作区自己
  填不了。`NO_MENTION` 的覆盖前提看的是这一种。
"""

import threading

from ..contract import fail
from ..skills import criteria as _criteria
from ..skills import discovery as _discovery
from ..skills import events as _event_rules
from ..skills import text as _text
from ..skills.validate import (locate_unique, submit as _submit,
                               submit_label as _submit_label)
from .budget import Budget, LIMIT_FIELDS  # noqa: F401  Budget 从这里再导出

#: S5 的证据作用(§03.2)。工具不自动裁决,语义由模型负责。
EVIDENCE_ROLES = ("support", "exclude", "uncertain")

#: S6 的终止动作与可选结论(§06 review.v1)。
REVIEW_FINDINGS = ("SUPPORT", "EXCLUDE", "CONFLICT", "INSUFFICIENT")

#: 复核子分支可调的工具 —— 只读 S1–S4,**无提交权**(§03.2)。
REVIEW_TOOLS = ("read_definition", "read_note", "search_note", "read_context")

PAGE_SIZE = 40        # S2/S3 分页的默认页长


class Workspace:
    """一份小结 × 一个表型 = 一个任务(§01.1 `task_key = (doc_key, phenotype)`)。"""

    def __init__(self, doc_key, raw, card, budget, note_sha256=None,
                 on_submit=None, depth=0, criteria=None):
        # 空白正文是数据配置错误,**阻断批次** —— 空文书会被判 complete 的话,
        # NO_MENTION 就直接拿到 NEG 了(§03.3 第 4 条)。
        if not isinstance(raw, str) or not raw.strip():
            fail(f"{doc_key} 的正文为空或全空白 —— 缺正文不能当作缺省阴性,"
                 "数据配置错误应阻断批次")
        if note_sha256 is not None and _text.digest(raw) != note_sha256:
            fail(f"{doc_key} 的原文哈希与清单不符 —— 正文缺失或错版都阻断批次")
        self.doc_key = doc_key
        self.phenotype = card["phenotype"]
        self.depth = depth
        self._raw = raw
        self._card = dict(card)
        self._budget = budget
        self._units = {u["id"]: u for u in _text.units(raw)}
        self._retrieved, self._included, self._verified = [], [], []
        self._evidence = []
        self._reviews = []
        # S9 的事件表与 S10 的条件认领。两者都**只追加**:矛盾的事件并列保存,
        # 同一条条件被认领两次也各记一行,由报告去看模型改了主意没有。
        self._events = []
        self._claims = []
        # S10 的条件集。**整份条件集按表型取一项** —— 工作区里只有一张卡,
        # 所以这里只留当前表型那一份,其他 15 项结构上就进不来。
        self._criteria = (criteria or {}).get("phenotypes", {}).get(
            card["phenotype"])
        self._last = None
        self._on_submit = on_submit
        self._lock = threading.Lock()
        self._open = True

    # ---------------------------------------------------------------- 内务

    def _live(self):
        if not self._open:
            fail(f"工作区 {self.doc_key}/{self.phenotype} 已销毁 —— "
                 "不同任务不得继承任何状态")

    def _mark(self, bucket, unit_ids):
        with self._lock:
            for unit_id in unit_ids:
                if unit_id not in bucket:
                    bucket.append(unit_id)
        return list(unit_ids)

    def spans(self):
        """三种范围的当前快照。"""
        return {"retrieved": list(self._retrieved), "included": list(self._included),
                "verified": list(self._verified)}

    def catalogue(self):
        """只读目录:有哪些单元、各占多少字节。**不登记任何可见性。**

        初屏要先知道放不放得下才能决定给多少,而"问大小"不该等于"已展示"。
        """
        self._live()
        return [{"id": u["id"], "start": u["start"], "end": u["end"]}
                for u in self._units.values()]

    def include(self, unit_ids):
        """把已经取到的单元标为已展示。供循环裁剪初屏后按实际发出的范围登记。"""
        self._live()
        unknown = [i for i in unit_ids if i not in self._units]
        if unknown:
            fail(f"单元不存在:{unknown[:5]}")
        return self._mark(self._included, unit_ids)

    def confirm_sent(self, unit_ids, *, truncated=None):
        """网关回填 verified —— **只有它知道模板渲染后实际发出去了什么**。

        `truncated` 为 None 表示截断状态未知,此时一律不计 verified(§03.3)。
        """
        self._live()
        if truncated is not False:
            return {"verified": list(self._verified), "accepted": []}
        unknown = [i for i in unit_ids if i not in self._units]
        if unknown:
            fail(f"确认发送的单元不存在:{unknown[:5]}")
        # 空列表时 `_mark` 返回 [],原先用 `and` 串联会短路成"什么都没核实"
        # (code review 2026-12-19)。改成两句。
        self._mark(self._verified, unit_ids)
        return {"verified": list(self._verified), "accepted": list(unit_ids)}

    def coverage(self):
        """`NO_MENTION` 的覆盖前提看 verified,不看 included。空集永远不是 FULL。"""
        return _text.coverage(self._raw, self._verified)

    def close(self):
        """按任务销毁,**释放引用**。返回只读痕迹,供事件日志登记。

        不承诺安全擦除 —— 解释器里别处可能还留着副本。这里只保证这个对象不再
        持有正文,并且重复 close 不会再交出痕迹。
        """
        if not self._open:
            fail(f"工作区 {self.doc_key}/{self.phenotype} 已销毁,痕迹只交一次")
        self._open = False
        trace = {"doc_key": self.doc_key, "phenotype": self.phenotype,
                 "spans": self.spans(), "evidence": list(self._evidence),
                 "reviews": list(self._reviews), "coverage": self.coverage(),
                 # S9、S10 的痕迹一并交出 —— 结构审计要能看出模型是先查后判
                 # 还是直接判的,而这两张表是唯一的记录。
                 "events": list(self._events),
                 "criteria_claims": list(self._claims)}
        self._raw, self._units, self._evidence = None, {}, []
        self._events, self._claims = [], []
        return trace

    def __enter__(self):
        return self

    def __exit__(self, *_):
        if self._open:
            self.close()
        return False

    # ------------------------------------------------------------ S1 – S5

    #: S1 交给模型的字段。`source`、`revision`、`sha256`、`hash_scheme` 是审计
    #: 字段 —— 它们不在初始载荷里,工具回传也不该把它们补回去(审查 2026-12-18)。
    MODEL_VISIBLE_CARD = ("phenotype", "definition_text", "inclusion",
                          "exclusion", "time_window", "no_mention")

    def read_definition(self, audit=False):
        """S1 —— 只读定义卡。默认只给模型该看的六个字段。

        `audit=True` 给全卡,供调度器与审计读版本与摘要。
        """
        self._live()
        if audit:
            return dict(self._card)
        return {k: self._card[k] for k in self.MODEL_VISIBLE_CARD}

    def read_note(self, unit_ids=None, cursor=None, page_size=PAGE_SIZE,
                  charged=True):
        """S2 —— 原序文本、行号、原始字节区间、下一页。

        省略范围请求全文;过长则分页。返回里带 `unread`,因为**搜索过全文不等于
        读过全文**,而 `verified` 还要等网关回填。
        """
        self._live()
        # `charged=False` 只给系统自动提供的首屏。§02.3:首屏、提交校验和日志
        # 不另算模型请求 —— 工具步同理,否则两个显式动作会被记成三步。
        if charged:
            self._budget.spend("tool_steps")
        wanted = list(self._units) if unit_ids is None else list(unit_ids)
        unknown = [i for i in wanted if i not in self._units]
        if unknown:
            fail(f"单元不存在:{unknown[:5]} —— 行号越界返回错误")
        start = _cursor_index(cursor, wanted)
        page = wanted[start:start + page_size]
        # **只把真正返回的那一页标成已展示。** 原先先按全量标记再裁剪返回值,
        # 于是裁剪只影响返回的列表,`included` 仍是全集 —— 初屏的 token 预算
        # 对每轮重算视图的 V0 完全失效(code review 2026-12-19)。
        self._mark(self._included, page)
        return {"units": [dict(self._units[i]) for i in page],
                "total": len(wanted),
                "cursor": page[-1] if start + page_size < len(wanted) else None,
                "spans": self.spans(), "coverage": self.coverage()}

    def search_note(self, queries, cursor=None, page_size=PAGE_SIZE):
        """S3 —— 搜索**完整当前小结**,返回命中总数、分页位置和游标。

        空命中只返回空集合,**不推断阴性**。命中位置进 `retrieved`,不进 `included`
        —— 展示结果只计实际返回的原文片段。
        """
        self._live()
        self._budget.spend("tool_steps")
        hits = [list(h) for h in _text.search(self._raw, queries)]
        start = int(cursor or 0)
        if start < 0 or start > len(hits):
            fail(f"游标越界:{cursor!r},命中 {len(hits)} 处")
        page = hits[start:start + page_size]
        self._mark(self._retrieved, [h[0] for h in page])
        return {"hits": page, "total": len(hits),
                "cursor": start + page_size if start + page_size < len(hits) else None,
                "spans": self.spans()}

    def read_context(self, anchor, radius=1):
        """S4 —— 锚点前后各 radius 个非空行。半径为非负整数。"""
        self._live()
        self._budget.spend("tool_steps")
        ids = _text.context(self._raw, anchor, radius)
        self._mark(self._included, ids)
        return {"units": [dict(self._units[i]) for i in ids],
                "spans": self.spans(), "coverage": self.coverage()}

    def record_evidence(self, unit, quote, role, when=None, subject=None):
        """S5 —— 存模型提出的证据关系,返回证据 ID 与区间。

        **工具不自动裁决。** 同一事件的支持与反证都保留,语义由模型负责;这里只
        核对位置能在**实际可见范围**内唯一定位 —— 与 S7 共用同一个定位器。
        """
        self._live()
        if role not in EVIDENCE_ROLES:
            fail(f"证据作用非法:{role!r},只允许 {list(EVIDENCE_ROLES)}")
        if unit not in self._units:
            fail(f"证据单元不存在:{unit!r}")
        if unit not in self._included:
            fail(f"{unit} 尚未展示过,不能登记为证据 —— 先 read_note 或 read_context")
        if not isinstance(quote, str) or not quote.strip():
            fail("引文不能为空白 —— 纯空白能匹配上任何空白,不算定位。"
                 "S5 与 S7 同标准(§03.4)")
        span = locate_unique(self._units[unit], quote, self._raw)
        item = {"evidence_id": f"E{len(self._evidence) + 1:04d}", "unit": unit,
                "quote": quote, "role": role, "span": span,
                "when": when, "subject": subject}
        self._evidence.append(item)
        return dict(item)

    def evidence(self, evidence_ids=None):
        """任务内的证据表。证据 ID 只在任务内有效。"""
        self._live()
        if evidence_ids is None:
            return [dict(e) for e in self._evidence]
        known = {e["evidence_id"]: e for e in self._evidence}
        missing = [i for i in evidence_ids if i not in known]
        if missing:
            fail(f"证据 ID 不存在:{missing[:5]} —— 只在本任务内有效")
        return [dict(known[i]) for i in evidence_ids]

    # --------------------------------------------------------- S8 – S10

    #: 一次 `discover_evidence` 最多铺几个概念。封顶是为了让一次工具步的代价
    #: 可预期 —— 不封顶的话一次调用能把整篇正文按任意多个词扫一遍。
    MAX_CONCEPTS = 12

    def discover_evidence(self, concepts, page_size=PAGE_SIZE):
        """S8 —— 按模型给的表达形式回查全文,按出处分组呈现。

        **不判断,不扩展词义。** 模型交来 `CHF`、`congestive heart failure`、
        `diastolic dysfunction`、`LVEF` 这些它想找的说法,这里只铺正字法变体
        (`skills.discovery.variants`)、搜全文、按 section 归类、抽出数值单位,
        并把**未读范围**一并列出。

        `absence_established` 恒为 `False`。空命中不是缺席 —— 这与 S3 的
        「空命中只返回空集合,不推断阴性」是同一条,写进返回值是因为 S8 把证据
        "集中呈现"之后,一张空表格比一个空列表更容易被读成"查过了,没有"。
        """
        self._live()
        self._budget.spend("tool_steps")
        if isinstance(concepts, str):
            concepts = [concepts]
        if not isinstance(concepts, (list, tuple)) or not concepts:
            fail("检索概念不能为空 —— 要查什么由模型给,本工具不替它想")
        if len(concepts) > self.MAX_CONCEPTS:
            fail(f"一次最多 {self.MAX_CONCEPTS} 个概念,收到 {len(concepts)} 个")

        sections = _text.sections(self._raw)
        asked, hits = [], {}
        for concept in concepts:
            forms, truncated = _discovery.variants(concept)
            asked.append({"concept": concept, "variants": forms,
                          "variants_truncated": truncated})
            for unit_id, start, end in _text.search(self._raw, forms):
                hits.setdefault(unit_id, set()).add((start, end))

        ordered = [u for u in self._units if u in hits]      # 原序,不按命中数排
        self._mark(self._retrieved, ordered)                 # 搜到 ≠ 读到
        shown, coordinates = ordered[:page_size], ordered[page_size:]
        self._mark(self._included, shown)

        grouped = {}
        for unit_id in shown:
            unit = self._units[unit_id]
            # 数值区间**换算成全局字节偏移**。`discovery.numbers` 按行内偏移算,
            # 而这个返回值里的命中区间、`record_evidence` 的 span 和审计表用的
            # 都是全局坐标 —— 同一份返回值里混两把尺子,引用时必错一处。
            numbers = [{**n, "span": [n["span"][0] + unit["start"],
                                      n["span"][1] + unit["start"]]}
                       for n in _discovery.numbers(unit["text"])]
            grouped.setdefault(sections.get(unit_id, ""), []).append(
                {"unit": unit_id, "text": unit["text"],
                 "hits": sorted(list(h) for h in hits[unit_id]),
                 "numbers": numbers})
        # **两种"没读"分开报**(P0 的同一条:请求覆盖与已确认覆盖不能混)。
        # `unshown` 是工具从没展示过的行,`unverified` 是网关没确认送达的行 ——
        # 前者回答"还有哪里没看",后者才是 `NO_MENTION` 的前提。
        return {"concepts": asked, "sections": grouped,
                "coordinates_only": [{"unit": u, "section": sections.get(u, ""),
                                      "hits": sorted(list(h) for h in hits[u])}
                                     for u in coordinates],
                "total_hits": sum(len(h) for h in hits.values()),
                "units_matched": len(ordered),
                "unshown": [u for u in self._units if u not in self._included],
                "unverified": self.coverage()["unread"],
                "absence_established": False,
                "spans": self.spans(), "coverage": self.coverage()}

    def analyze_events(self, items):
        """S9 —— 把已登记的证据整理成事件表。**追加不覆盖。**

        五个维度的取值由模型给,本工具只校验取值在词表内、证据 ID 在本任务内
        (`evidence()` 自己会查),然后按顺序编号存下。同一条证据可以挂多条互相
        矛盾的事件,两条都留着 —— 审查原文:「矛盾证据并列,不能互相覆盖」。
        """
        self._live()
        self._budget.spend("tool_steps")
        if not isinstance(items, (list, tuple)) or not items:
            fail("事件列表不能为空")
        checked = [_event_rules.check(i) for i in items]
        for item in checked:
            self.evidence([item["evidence_id"]])     # 不在本任务内就在这里失败
        recorded = []
        for item in checked:
            entry = {"event_id": f"EV{len(self._events) + 1:04d}", **item}
            self._events.append(entry)
            recorded.append(dict(entry))
        return {"recorded": recorded, "events": [dict(e) for e in self._events],
                "total": len(self._events)}

    def events(self):
        """任务内的事件表。与证据表一样每轮重呈,所以要能单独取。"""
        self._live()
        return [dict(e) for e in self._events]

    def criteria_claims(self):
        """最近一次条件矩阵。没调过 S10 就是空表 —— **不预先呈现**:
        条件要花一个工具步才看得到,这与其他工具一视同仁。
        """
        self._live()
        if not self._claims:
            return []
        return [dict(r) for r in self._claims[-1]["criteria"]]

    def verify_criteria(self, claims=()):
        """S10 —— 返回本表型的完整条件矩阵,把模型的认领挂上去。**不给标签。**

        条件来自冻结条件集,每条的原文已由 `criteria.load` 核过是卡字段的逐字
        子串。没被认领的条件留 `unresolved` —— 「还没有证据」与「不满足」不是
        一回事,混成一格就等于把缺证据算成反证。

        带阈值的条件,模型给了 `value` 与 `unit` 就由 `criteria.compare` **复算**
        一次,算术结论单列在 `arithmetic` 里,不覆盖模型给的 `status`:算得出
        `55 > 40` 不等于"这份小结记录了心衰"。
        """
        self._live()
        self._budget.spend("tool_steps")
        if self._criteria is None:
            fail(f"{self.phenotype} 没有加载冻结条件集 —— S10 不能凭卡的散文现切"
                 "条件,那样同一张卡在不同任务上会切出不同的条件集")
        known = {c["id"]: c for c in self._criteria["criteria"]}
        claimed = {}
        for claim in claims or ():
            if not isinstance(claim, dict):
                fail("条件认领必须是对象")
            unknown = sorted(set(claim) - {"criterion_id", "status",
                                           "evidence_ids", "value", "unit"})
            if unknown:
                fail(f"条件认领含未知字段 {unknown}")
            criterion_id = claim.get("criterion_id")
            if criterion_id not in known:
                fail(f"条件 {criterion_id!r} 不属于 {self.phenotype} —— "
                     f"可选 {sorted(known)}")
            if criterion_id in claimed:
                fail(f"条件 {criterion_id} 在同一次调用里认领了两次")
            status = claim.get("status")
            if status not in _criteria.CLAIM_STATUSES:
                fail(f"{criterion_id} 的状态非法:{status!r},"
                     f"只允许 {list(_criteria.CLAIM_STATUSES)}")
            ids = list(claim.get("evidence_ids") or ())
            self.evidence(ids)                       # 证据 ID 只在本任务内有效
            if status == "supported" and not ids:
                fail(f"{criterion_id} 认领为 supported 却没有证据 —— "
                     "支持必须有出处,这与 S7 对 POS 的要求同一条")
            claimed[criterion_id] = {"status": status, "evidence_ids": ids,
                                     "value": claim.get("value"),
                                     "unit": claim.get("unit")}

        matrix = []
        for criterion in self._criteria["criteria"]:
            claim = claimed.get(criterion["id"])
            row = {"criterion_id": criterion["id"], "field": criterion["field"],
                   "text": criterion["text"], "threshold": criterion["threshold"],
                   "status": claim["status"] if claim else "unresolved",
                   "evidence_ids": claim["evidence_ids"] if claim else [],
                   "arithmetic": _criteria.compare(
                       criterion["threshold"],
                       claim["value"] if claim else None,
                       claim["unit"] if claim else None)}
            matrix.append(row)
        self._claims.append({"criteria": [dict(r) for r in matrix]})
        return {"phenotype": self.phenotype, "group": self._criteria["group"],
                "revision": self._criteria["revision"], "criteria": matrix,
                "label": None,
                "note": "criteria only; the label is the model's to decide"}

    # ---------------------------------------------------------------- S6

    def review(self, question, evidence_ids=(), *, max_depth=None):
        """S6 —— 开一个只读复核分支。**无提交权**,终止动作是 `return_review`。

        深度上限取自共享预算的 `child_depth`(§02.3「深度按父子路径计算」),
        `max_depth` 只做显式覆盖。预算给 0 就是不允许复核。

        分支**自带视图**:它读什么不改父任务的 included —— 原先分支把调用直接
        转给父任务,于是子分支一读,父任务的可见范围就变了(审查 2026-12-18)。
        """
        self._live()
        limit = self._budget.child_depth if max_depth is None else max_depth
        if self.depth >= limit:
            fail(f"复核深度已达上限 {limit} —— v1.1 默认只允许一层,"
                 "预算给 0 就是不允许复核")
        if not isinstance(question, str) or not question.strip():
            fail("复核问题不能为空")
        return ReviewBranch(self, question, self.evidence(list(evidence_ids)))

    def accept_review(self, finding, evidence):
        """父任务接收复核意见。**不自动改写主答案**(§05.3)。

        复核者发现新证据时,必须把原文与位置返回父任务,父任务接收后才可引用。

        **先全部校验,再落账。** 原先一边标可见一边登记,于是一条无效证据被拒时,
        父任务的可见范围已经被它改过了(审查 2026-12-18)。
        """
        self._live()
        if finding not in REVIEW_FINDINGS:
            fail(f"复核结论非法:{finding!r},只允许 {list(REVIEW_FINDINGS)}")
        items = list(evidence)
        for item in items:
            if set(item) != {"unit", "quote"}:
                fail("复核证据只允许 unit 与 quote 两个字段")
            if item["unit"] not in self._units:
                fail(f"复核证据的单元不存在:{item['unit']!r}")
            if item["unit"] not in self._included:
                fail(f"{item['unit']} 父任务从未见过 —— 复核不能把未展示的行"
                     "塞进父任务的可见范围")
            locate_unique(self._units[item["unit"]], item["quote"], self._raw)
        accepted = [self.record_evidence(i["unit"], i["quote"], "uncertain")
                    for i in items]
        record = {"question": None, "finding": finding,
                  "evidence_ids": [a["evidence_id"] for a in accepted]}
        self._reviews.append(record)
        return dict(record)

    # ---------------------------------------------------------------- S7

    def submit(self, proposal, repairable=True):
        """S7 —— 只验结构、出处与权限,**禁止调用评分器**。

        可见范围用 `included`:模型能引的只能是工具实际展示过的行。覆盖前提
        (`NO_MENTION`)另用 `verified`,由 validate 自己去查。
        """
        self._live()
        result = _submit(proposal, self._raw, self._included,
                         self._card["no_mention"], repairable=repairable,
                         verified_ids=self._verified)
        self._last = result
        if self._on_submit is not None:
            self._on_submit(result, list(self._included))
        return result

    def submit_label(self, proposal, *, request_coverage):
        """S7 的仅标签版(Z)。**不查引文,因为 Z 的输出里没有引文。**

        走的是同一个回调,所以终态、审计行和一次性都与 D 一样;
        不同的只有"合格"的判据(实验设计 2026-12-19)。
        """
        self._live()
        result = _submit_label(proposal, request_coverage=request_coverage)
        self._last = result
        if self._on_submit is not None:
            self._on_submit(result, list(self._included))
        return result


class ReviewBranch:
    """S6 的只读子分支。只能调 S1–S4,终止动作 `return_review`。

    **自带视图。** 分支有自己的工作区,所以它读什么都不改父任务的 included;
    父任务只有在 `accept_review` 里显式接收后才看得到那些证据(§05.3)。
    预算仍是共享的那一份 —— 分支的读取照样花父任务的额度。
    """

    def __init__(self, parent, question, evidence):
        self._parent = parent
        self.question = question
        self.evidence_in = evidence
        self.depth = parent.depth + 1
        self._view = Workspace(parent.doc_key, parent._raw, parent._card,
                               parent._budget, depth=self.depth)
        self._open = True

    def __getattr__(self, name):
        if name in REVIEW_TOOLS:
            return getattr(self._view, name)
        if name in ("submit", "review", "accept_review", "close"):
            fail(f"复核分支不能调用 {name} —— 子任务无提交权,也不能再委派")
        raise AttributeError(name)

    def spans(self):
        return self._view.spans()

    def return_review(self, finding, evidence=()):
        """分支返回,**不是 submit**。父任务接收后才可引用其中的证据。"""
        if not self._open:
            fail("复核分支已返回")
        if finding not in REVIEW_FINDINGS:
            fail(f"复核结论非法:{finding!r},只允许 {list(REVIEW_FINDINGS)}")
        self._open = False
        return {"finding": finding, "evidence": [dict(e) for e in evidence]}


def _cursor_index(cursor, ordered):
    if cursor is None:
        return 0
    if cursor not in ordered:
        fail(f"游标 {cursor!r} 不在本次范围内")
    return ordered.index(cursor) + 1
