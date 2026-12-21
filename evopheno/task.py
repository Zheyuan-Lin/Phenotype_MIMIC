"""Per-task execution: input, budget and the only interface a strategy may use.

Strategies send requests through `Context.call` and run skills through `Context.tool`;
both are billed and logged here. A Context is discarded when its task ends.
"""

import dataclasses
import json

from .client import ContextExceeded, CountFailed, Reply
from .core import DataError
from .skills import text as _text
from .skills import tools as _tools

TOOL_BUDGET_EXHAUSTED = "tool budget exhausted; submit your label"


class BudgetExhausted(DataError):
    """The task ran out of budget; recorded as FAIL(BUDGET)."""


@dataclasses.dataclass
class TaskInput:
    """Everything the model may see: this note and this definition card."""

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
    """Usage counters. Missing usage is counted separately, never filled with 0."""

    def __init__(self, caps):
        self.caps = dict(caps)
        self.used = {k: 0 for k in caps}
        self.usage_missing = 0

    def check(self, field):
        if self.used[field] >= self.caps[field]:
            raise BudgetExhausted(f"{field} exhausted ({self.caps[field]})")

    def before_request(self):
        for field in ("model_requests", "input_tokens", "output_tokens"):
            self.check(field)
        self.used["model_requests"] += 1

    def after_reply(self, reply):
        if reply.input_tokens is None or reply.output_tokens is None:
            self.usage_missing += 1
            self.used["input_tokens"] += reply.prompt_tokens_counted or 0
        else:
            self.used["input_tokens"] += reply.input_tokens
            self.used["output_tokens"] += reply.output_tokens

    def record(self):
        return {**self.used, "usage_missing": self.usage_missing}


class Context:
    """`clients` maps role -> Client."""

    def __init__(self, task, clients, budget, log, *, skills=(), decoding=None,
                 prompt_block=""):
        self.task = task
        self.clients = clients
        self.budget = budget
        self.skills = tuple(skills)
        self.prompt_block = prompt_block
        self._log = log
        decoding = dict(decoding or {})
        self._max_tokens = decoding.pop("max_tokens", 256)
        self._decoding = decoding
        self._seq = 0

    def _emit(self, **event):
        self._seq += 1
        self._log({"doc_key": self.task.doc_key, "phenotype": self.task.phenotype,
                   "seq": self._seq, **event})

    async def call(self, role, messages, *, step):
        """Count first, then log `sent`, then send: `sent` always means the model got it."""
        client = self.clients[role]
        self.budget.before_request()
        first = self.budget.used["model_requests"] == 1
        try:
            body, counted = await client.prepare(messages, max_tokens=self._max_tokens,
                                                 decoding=self._decoding)
        except (ContextExceeded, CountFailed) as err:
            # Nothing was sent. A note that does not fit fails its own task only;
            # first_turn marks the cases where the note could never be read at all.
            error = "CONTEXT" if isinstance(err, ContextExceeded) else "COUNT_FAILED"
            self._emit(kind="not_sent", role=role, step=step, error=error,
                       first_turn=first, detail=str(err))
            self.budget.used["model_requests"] -= 1
            if error == "CONTEXT":
                raise
            return Reply(error=error)
        self._emit(kind="sent", role=role, step=step, model=client.endpoint.model,
                   messages=messages)
        reply = await client.post(body, counted)
        self.budget.after_reply(reply)
        self._emit(kind="reply", role=role, step=step, text=reply.text,
                   finish=reply.finish, served_model=reply.model,
                   input_tokens=reply.input_tokens, output_tokens=reply.output_tokens,
                   counted_input_tokens=reply.prompt_tokens_counted,
                   latency_ms=reply.latency_ms, error=reply.error)
        return reply

    def tool(self, name, args, *, step):
        """Run an open skill. Bad arguments become an error observation, never an exception."""
        if name not in self.skills:
            observation = {"error": f"tool {name!r} is not available"}
        elif self.budget.used["tool_steps"] >= self.budget.caps["tool_steps"]:
            # Ends the step, not the task, so tool-heavy configs are not penalised
            # with FAIL(BUDGET) before they can submit.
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
