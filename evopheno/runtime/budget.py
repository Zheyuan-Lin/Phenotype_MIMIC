"""共享预算 —— 规范 v1.1 §02.3「计费与所有权」。

**预算以运行和任务键绑定,整个任务只有一份。** 父子分支共用;禁止在 workspace
构造时重新注入额度 —— 换个新 Budget 就能把耗尽的额度清零。

核心是三元核算:发送前在事务里检查 `used + reserved + requested ≤ cap`。只记
`used` 是不够的 —— 并行分支各自"还没花"的额度必须先占住,否则两个分支会各自
通过检查再双双发出。

**超时不视作免费。** 预留在发送前就扣,请求发出去了额度就是用掉了;只有能证明
未发出才允许撤销。用量未知时保留保守预留(`run.json` 的
`unknown_usage_policy: hold_reservation`),等幂等查账之后再结算。
"""

import contextlib
import threading

from ..contract import fail

#: 可管控的额度。深度不在这里 —— 它按父子**路径**算,不是累加量。
BUDGET_FIELDS = ("model_requests", "tool_steps", "input_tokens", "output_tokens",
                 "concurrent_requests")

#: 路径深度与截止时间单独管,因为它们不是"花掉就少一点"的量。
LIMIT_FIELDS = ("child_depth", "deadline_ms")


def _usage_int(value, field):
    """服务报回来的用量。**接受整数值的浮点** —— `10.0` 是合法 JSON,
    把它当非法会让一次成功的回答被记成技术失败(code review 2026-12-19)。"""
    if isinstance(value, bool):
        fail(f"{field} 的实际用量不能是布尔值")
    if isinstance(value, float):
        if not value.is_integer():
            fail(f"{field} 的实际用量必须是整数,收到 {value!r}")
        value = int(value)
    if not isinstance(value, int) or value < 0:
        fail(f"{field} 的实际用量必须是非负整数,收到 {value!r}")
    return value


def _positive_int(value, what):
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        fail(f"{what}必须是正整数,收到 {value!r} —— 负数会返还额度")
    return value


class Budget:
    """一个任务一份。检查与写入在同一把锁里。"""

    def __init__(self, *, child_depth=0, deadline_ms=None, **caps):
        unknown = sorted(set(caps) - set(BUDGET_FIELDS))
        if unknown:
            fail(f"预算含未知字段 {unknown},可选 {list(BUDGET_FIELDS)}")
        for field, cap in caps.items():
            if isinstance(cap, bool) or not isinstance(cap, int) or cap < 0:
                fail(f"{field} 的上限必须是有限非负整数,收到 {cap!r}")
        if isinstance(child_depth, bool) or not isinstance(child_depth, int) \
                or child_depth < 0:
            fail(f"child_depth 必须是非负整数,收到 {child_depth!r}")
        if deadline_ms is not None and (isinstance(deadline_ms, bool)
                                        or not isinstance(deadline_ms, int)
                                        or deadline_ms < 1):
            fail(f"deadline_ms 必须是正整数或 None,收到 {deadline_ms!r}")
        self.caps = {f: caps.get(f, 0) for f in BUDGET_FIELDS}
        self.child_depth = child_depth
        self.deadline_ms = deadline_ms
        self.used = dict.fromkeys(BUDGET_FIELDS, 0)
        self.reserved = dict.fromkeys(BUDGET_FIELDS, 0)
        #: 实际超出上限的量。服务报回来的用量可以超过预留 —— 那是事实,
        #: 要记下来并让报告看见,而不是把余额算成负数了事。
        self.overspent = dict.fromkeys(BUDGET_FIELDS, 0)
        self._lock = threading.Lock()

    # ------------------------------------------------------------ 核算

    def available(self, field):
        with self._lock:
            return self.caps[field] - self.used[field] - self.reserved[field]

    def remaining(self):
        """给模型看的剩余额度(§05.3「使用运行时显示的剩余额度」)。

        **不返回负数** —— 给模型看的是「还能花多少」,超支的事实另记在
        `overspent` 里,由报告呈现,不混进这个数。
        """
        with self._lock:
            return {f: max(0, self.caps[f] - self.used[f] - self.reserved[f])
                    for f in BUDGET_FIELDS}

    def accounting(self):
        """给审计看的全量账:上限、已用、预留、超支。"""
        with self._lock:
            return {"caps": dict(self.caps), "used": dict(self.used),
                    "reserved": dict(self.reserved),
                    "overspent": {f: v for f, v in self.overspent.items() if v}}

    def _take_all(self, wants, bucket):
        """**一次性**占用多项额度。任一项不够就一项都不占。

        原先逐项占用,第三项失败时前两项已经扣下去了(审查 2026-12-18 实测);
        调用方看到 DataError 却不知道额度已经少了一块。
        """
        for field, amount in wants.items():
            if field not in BUDGET_FIELDS:
                fail(f"预算字段未知:{field!r}")
            _positive_int(amount, f"{field} 的消费量")
        with self._lock:
            short = [(f, a) for f, a in wants.items()
                     if self.used[f] + self.reserved[f] + a > self.caps[f]]
            if short:
                field, amount = short[0]
                fail(f"{field} 预算耗尽(上限 {self.caps[field]},已用 "
                     f"{self.used[field]},预留 {self.reserved[field]},"
                     f"本次 {amount})—— 资源耗尽不能自动选择任意草稿,"
                     "也不能伪装成临床不确定")
            for field, amount in wants.items():
                bucket[field] += amount

    def spend(self, field, amount=1):
        """直接记为已用。工具步这类立即发生、用量已知的动作走这里。"""
        self._take_all({field: amount}, self.used)

    # -------------------------------------------------------- 预留与结算

    @contextlib.contextmanager
    def reserve(self, requests=1, *, input_tokens=0, output_tokens=0):
        """发送前原子预留,返回后结算 —— §04.3 第 2、4 步。

        退出时若未调用 `settle`,预留**保留不释放**:那是"已发出但用量未知"的
        状态,不能当成没花。只有 `cancel()` 能撤销,且仅限可证明未发出。
        """
        wants = {"model_requests": requests}
        for field, amount in (("input_tokens", input_tokens),
                              ("output_tokens", output_tokens)):
            if amount:
                wants[field] = amount
        self._take_all(wants, self.reserved)          # 全有或全无
        ticket = _Ticket(self, requests, input_tokens, output_tokens)
        try:
            yield ticket
        finally:
            ticket._close()


class _Ticket:
    """一次预留。结算把预留转成实际用量并释放未用部分。"""

    __slots__ = ("_budget", "_held", "_done")

    def __init__(self, budget, requests, input_tokens, output_tokens):
        self._budget = budget
        self._held = {"model_requests": requests, "input_tokens": input_tokens,
                      "output_tokens": output_tokens}
        self._done = False

    def settle(self, *, input_tokens=None, output_tokens=None):
        """按真实用量结算,释放未用预留。未知的那项**保留预留**。

        一次预留只结算一次 —— 重复结算会把同一笔用量记两遍(审查 2026-12-18)。
        """
        if self._done:
            fail("这笔预留已经结算或撤销过 —— 每个 request_id 只结算一次")
        actual = {"model_requests": self._held["model_requests"],
                  "input_tokens": input_tokens, "output_tokens": output_tokens}
        # **先全部校验再落账。** 原先在修改循环里校验,第二项非法时第一项已经
        # 记进 used、第二项的预留永久滞留(code review 2026-12-19)。
        clean = {}
        for field, spent in actual.items():
            if spent is None:                     # 用量未知 —— 保守预留留着
                continue
            clean[field] = _usage_int(spent, field)
        with self._budget._lock:
            for field, spent in clean.items():
                self._budget.reserved[field] -= self._held[field]
                self._budget.used[field] += spent
                self._held[field] = 0
                # **实际超支保留原值并标记**,不截平(审查 2026-12-19:上限 10、
                # 预留 8、实耗 20,余额被算成 −10 却无人知道)。服务真花了多少就是
                # 多少,把它压回上限等于把超支藏起来。
                if self._budget.used[field] > self._budget.caps[field]:
                    self._budget.overspent[field] = (
                        self._budget.used[field] - self._budget.caps[field])
            self._done = True

    def cancel(self):
        """撤销预留。**仅限能证明请求未发出**(§02.3)。"""
        if self._done:
            fail("这笔预留已经结算或撤销过")
        with self._budget._lock:
            for field, held in self._held.items():
                self._budget.reserved[field] -= held
                self._held[field] = 0
            self._done = True

    def _close(self):
        """既没结算也没撤销 —— 当成"已发出、用量未知",**三项预留全部保留**。

        原先只留请求数、把 token 预留放掉了(审查 2026-12-18)。用量未知时放掉
        token 预留等于默认它没花 token,而 `hold_reservation` 要的正是相反。
        """
        self._done = True
