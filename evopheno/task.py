"""单个任务的执行环境:输入、预算、受限调用接口(docs 03「一项任务如何执行」)。

策略只通过 `Context.call` 发模型请求、通过 `Context.tool` 用技能。两者都在这里
计费、留痕。任务结束即丢弃 Context,跨任务不留任何状态。
"""

import dataclasses
import json

from .client import ContextExceeded
from .core import DataError
from .skills import text as _text
from .skills import tools as _tools


class BudgetExhausted(DataError):
    """任务预算耗尽。由运行器记为 FAIL(BUDGET)。"""


@dataclasses.dataclass
class TaskInput:
    """模型可见的全部内容:本份小结与当前定义卡。不含患者键或分区。"""

    doc_key: str
    phenotype: str
    card: dict
    note: str
    criteria: dict = None

    @property
    def units(self):
        return _text.units(self.note)


@dataclasses.dataclass
class Outcome:
    label: int = None
    reason: str = None
    detail: dict = None

    @property
    def final_state(self):
        return "FAIL" if self.label is None else str(self.label)


class Budget:
    """计数器。每次已发生的请求都计费,用量缺失单独计数,不填 0。"""

    def __init__(self, caps):
        self.caps = dict(caps)
        self.used = {k: 0 for k in caps}
        self.usage_missing = 0

    def check(self, field):
        if self.used[field] >= self.caps[field]:
            raise BudgetExhausted(f"{field} 已用尽({self.caps[field]})")

    def before_request(self):
        for field in ("model_requests", "input_tokens", "output_tokens"):
            self.check(field)
        self.used["model_requests"] += 1

    def after_reply(self, reply):
        if reply.input_tokens is None or reply.output_tokens is None:
            self.usage_missing += 1
            # 输入按发送前计数保守记入,输出未知。缺失本身另报比例。
            self.used["input_tokens"] += reply.prompt_tokens_counted or 0
        else:
            self.used["input_tokens"] += reply.input_tokens
            self.used["output_tokens"] += reply.output_tokens

    def record(self):
        return {**self.used, "usage_missing": self.usage_missing}


TOOL_BUDGET_EXHAUSTED = "tool budget exhausted; submit your label"


class Context:
    """策略可用的受限接口。`clients` 是角色 → Client。"""

    def __init__(self, task, clients, budget, log, *, skills=(), decoding=None,
                 max_tokens=256, prompt_block="", attempt=1):
        self.task = task
        self.clients = clients
        self.budget = budget
        self.skills = tuple(skills)
        self.prompt_block = prompt_block
        self._log = log
        self._decoding = {k: v for k, v in (decoding or {}).items() if k != "max_tokens"}
        self._max_tokens = (decoding or {}).get("max_tokens", max_tokens)
        self._attempt = attempt
        self._seq = 0

    def _emit(self, **event):
        self._seq += 1
        self._log({"doc_key": self.task.doc_key, "phenotype": self.task.phenotype,
                   "attempt": self._attempt, "seq": self._seq, **event})

    async def call(self, role, messages, *, step):
        """发一次请求。先写 `sent` 再发送,所以中断后能区分“未发出”与“已发出无回执”(R2)。"""
        client = self.clients[role]
        self.budget.before_request()
        first = self.budget.used["model_requests"] == 1
        self._emit(kind="sent", role=role, step=step, model=client.endpoint.model,
                   messages=messages)
        try:
            reply = await client.send(messages, max_tokens=self._max_tokens,
                                      decoding=self._decoding)
        except ContextExceeded as err:
            # 放不下的小结记本任务 FAIL(CONTEXT),不阻断整轮:Build 实测约 0.5–1% 的
            # 小结超过 12,544 上下文,阻断会让整轮无法运行。首轮超限单独标记,报告时
            # 按“全文不可达”单列,不与模型答错混在一起。
            self._emit(kind="not_sent", role=role, step=step, error="CONTEXT",
                       first_turn=first, detail=str(err))
            self.budget.used["model_requests"] -= 1      # 确实没有发出
            raise
        self.budget.after_reply(reply)
        self._emit(kind="reply", role=role, step=step, text=reply.text,
                   finish=reply.finish, served_model=reply.model,
                   input_tokens=reply.input_tokens, output_tokens=reply.output_tokens,
                   counted_input_tokens=reply.prompt_tokens_counted,
                   latency_ms=reply.latency_ms, error=reply.error)
        return reply

    def tool(self, name, args, *, step):
        """执行一项已开放的技能。参数不合法返回错误观察,不抛出。"""
        if name not in self.skills:
            observation = {"error": f"tool {name!r} is not available"}
        elif self.budget.used["tool_steps"] >= self.budget.caps["tool_steps"]:
            # 工具次数用完只结束这一步,不结束任务:模型还能用剩下的请求提交。
            # 否则多用工具的配置会因 FAIL(BUDGET) 吃亏,比较就不公平。
            observation = {"error": TOOL_BUDGET_EXHAUSTED}
        else:
            self.budget.used["tool_steps"] += 1
            try:
                observation = _tools.TOOLS[name].run(self.task, args)
            except (DataError, KeyError, TypeError, ValueError) as err:
                observation = {"error": str(err)[:300]}
        self._emit(kind="tool", step=step, tool=name, args=args,
                   observation=json.loads(json.dumps(observation, default=str)))
        return observation
