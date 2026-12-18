"""当前任务工作区 —— 规范 §1.1。

一个工作区只装**一份小结**和**一个表型定义**。不透明文书键进来,只读视图和原文
索引出去。即使同一患者也**不读取其他住院** —— 工作区里根本没有别的文书,所以
"不借其他住院补证据"不是纪律而是结构。

**工作区按任务销毁。** close() 之后任何调用都报错,不会有上一条任务的草稿、提示
历史或工具返回留下来被下一条复用。

S1–S7 全部挂在这里:S1 读定义、S2 读原文、S3 搜索、S4 回读、S5 记证据、
S7 校验提交。S6 复核由调用方决定是否发起,不是必经步骤。
"""

import threading

from ..contract import fail
from ..skills import text as _text
from ..skills.validate import submit as _submit

#: 预算字段(§2.5)。子任务用同一任务的剩余额度,并行启动前先预留。
BUDGET_FIELDS = ("model_requests", "tool_steps", "child_depth")


class Budget:
    """所有分支**共享**的额度。不能靠委派绕开。

    上限必须是有限非负整数,消费量必须是正整数 —— 负数消费会**返还**额度
    (审查 2026-12-18 实测可用负数把用掉的加回来)。检查与写入在同一把锁里,
    所以两个线程不会各自通过检查再双双写入。
    """

    def __init__(self, **caps):
        unknown = sorted(set(caps) - set(BUDGET_FIELDS))
        if unknown:
            fail(f"预算含未知字段 {unknown}")
        for field, cap in caps.items():
            if isinstance(cap, bool) or not isinstance(cap, int) or cap < 0:
                fail(f"{field} 的上限必须是有限非负整数,收到 {cap!r}")
        self.caps = {f: caps.get(f, 0) for f in BUDGET_FIELDS}
        self.used = dict.fromkeys(BUDGET_FIELDS, 0)
        self._lock = threading.Lock()

    def spend(self, field, amount=1):
        """原子地占用额度。检查与写入不可分开 —— 分开就有交错窗口。"""
        if field not in BUDGET_FIELDS:
            fail(f"预算字段未知:{field!r}")
        if isinstance(amount, bool) or not isinstance(amount, int) or amount < 1:
            fail(f"消费量必须是正整数,收到 {amount!r} —— 负数会返还额度")
        with self._lock:
            if self.used[field] + amount > self.caps[field]:
                fail(f"{field} 预算耗尽({self.caps[field]})—— 资源耗尽不能自动选择"
                     "任意草稿,也不能伪装成临床不确定")
            self.used[field] += amount

    def remaining(self):
        with self._lock:
            return {f: self.caps[f] - self.used[f] for f in BUDGET_FIELDS}


class Workspace:
    """一份小结 × 一个表型 = 一个任务(§1.2 `task_key = (doc_key, phenotype)`)。"""

    def __init__(self, doc_key, raw, card, budget, note_sha256=None,
                 on_submit=None):
        # 空白正文是数据配置错误,**阻断批次** —— 原先空文书会被判 complete,
        # 于是 NO_MENTION 直接拿到 NEG(审查 2026-12-18)。
        if not isinstance(raw, str) or not raw.strip():
            fail(f"{doc_key} 的正文为空或全空白 —— 缺正文不能当作缺省阴性,"
                 "数据配置错误应阻断批次")
        if note_sha256 is not None and _text.digest(raw) != note_sha256:
            fail(f"{doc_key} 的原文哈希与清单不符 —— 正文缺失或错版都阻断批次")
        self.doc_key = doc_key
        self.phenotype = card["phenotype"]
        self._raw = raw
        self._card = dict(card)
        self._budget = budget
        self._units = {u["id"]: u for u in _text.units(raw)}
        self._shown = []                 # 实际展示过的单元,按原序去重
        self._evidence = []
        self._last = None
        # 发它的调度器留下的回执口 —— S7 通过后把结果登记回去,这样 commit
        # 不必信任一个 outcome 字符串(审查 2026-12-18)。
        self._on_submit = on_submit
        self._open = True

    # ---------------------------------------------------------------- 内务

    def _live(self):
        if not self._open:
            fail(f"工作区 {self.doc_key}/{self.phenotype} 已销毁 —— "
                 "不同任务不得继承任何状态")

    def _show(self, unit_ids):
        for unit_id in unit_ids:
            if unit_id not in self._shown:
                self._shown.append(unit_id)
        return list(unit_ids)

    def close(self):
        """按任务销毁,**释放引用**。返回这条任务的只读痕迹,供事件日志登记。

        不承诺安全擦除 —— 解释器里别处可能还留着副本。这里只保证这个对象不再
        持有正文,并且重复 close 不会再交出痕迹。
        """
        if not self._open:
            fail(f"工作区 {self.doc_key}/{self.phenotype} 已销毁,痕迹只交一次")
        self._open = False
        trace = {"doc_key": self.doc_key, "phenotype": self.phenotype,
                 "shown": list(self._shown), "evidence": list(self._evidence),
                 "coverage": _text.coverage(self._raw, self._shown)}
        self._raw, self._units, self._evidence = None, {}, []
        return trace

    def __enter__(self):
        return self

    def __exit__(self, *_):
        if self._open:
            self.close()
        return False

    # ------------------------------------------------------------ S1 – S5

    def read_definition(self):
        """S1 —— 只读定义卡及版本。"""
        self._live()
        return dict(self._card)

    def read_note(self, unit_ids=None):
        """S2 —— 全文或指定单元。能放下时给全文(§2.3「全文优先」)。

        返回里带 `unread`,因为**搜索过全文不等于读过全文**。
        """
        self._live()
        self._budget.spend("tool_steps")
        wanted = list(self._units) if unit_ids is None else list(unit_ids)
        unknown = [i for i in wanted if i not in self._units]
        if unknown:
            fail(f"单元不存在:{unknown[:5]} —— 行号越界返回错误")
        self._show(wanted)
        return {"units": [dict(self._units[i]) for i in wanted],
                "coverage": _text.coverage(self._raw, self._shown)}

    def search_note(self, queries):
        """S3 —— 搜索**完整当前小结**,返回全部命中位置与总数。

        展示结果只计实际返回的原文片段,所以这里不把命中行计入已读。
        """
        self._live()
        self._budget.spend("tool_steps")
        hits = _text.search(self._raw, queries)
        return {"hits": [list(h) for h in hits], "total": len(hits)}

    def read_context(self, anchor, radius=1):
        """S4 —— 命中行及半径。重叠区合并,未读区显式保留。"""
        self._live()
        self._budget.spend("tool_steps")
        ids = _text.context(self._raw, anchor, radius)
        self._show(ids)
        return {"units": [dict(self._units[i]) for i in ids],
                "coverage": _text.coverage(self._raw, self._shown)}

    def record_evidence(self, unit, quote, role, when=None, subject=None):
        """S5 —— 存模型提出的证据关系。

        **工具不自动裁决。** 同一事件的支持与反证都保留,语义由模型负责;这里只
        核对位置能落到原文上。
        """
        self._live()
        if unit not in self._units:
            fail(f"证据单元不存在:{unit!r}")
        # 位置与可见性都要在写入前验 —— 原先可以登记从未展示过的文本(审查
        # 2026-12-18)。S7 自己会拒未展示行,但证据表不该先被写脏。
        if unit not in self._shown:
            fail(f"{unit} 尚未展示过,不能登记为证据 —— 先 read_note 或 read_context")
        if quote not in self._units[unit]["text"]:
            fail(f"原句不在 {unit} 内 —— 逐字匹配,含大小写")
        item = {"unit": unit, "quote": quote, "role": role,
                "when": when, "subject": subject}
        self._evidence.append(item)
        return dict(item)

    # ---------------------------------------------------------------- S7

    def submit(self, proposal, repairable=True):
        """S7 —— 只验结构、出处与权限,**禁止调用评分器**。"""
        self._live()
        result = _submit(proposal, self._raw, self._shown,
                         self._card["no_mention"], repairable=repairable)
        self._last = result
        if self._on_submit is not None:
            self._on_submit(result, list(self._shown))
        return result
