"""Agent loop: each turn the model either calls an open skill or submits.

Submitting on the first turn is allowed. A malformed reply gets an error observation
and costs a request; running out of requests is FAIL(BUDGET).
"""

import json

from .. import prompts
from ..core import label_of, parse_object
from ..skills.tools import TOOLS
from ..task import Outcome

ENVELOPE_ERROR = 'reply must be exactly one JSON object {"action": ..., "args": {...}}'
SUBMIT_ERROR = 'submit args must be {"label": 0} or {"label": 1}'


def _system(ctx):
    text = prompts.system("agent", ctx.prompt_block)
    tools = [TOOLS[name].spec() for name in ctx.skills]
    return text + "\n\nAvailable tools: " + (json.dumps(tools) if tools else "none")


def _remaining(ctx):
    caps, used = ctx.budget.caps, ctx.budget.used
    return {"model_requests": caps["model_requests"] - used["model_requests"],
            "tool_steps": caps["tool_steps"] - used["tool_steps"]}


async def agent(task, ctx):
    messages = [{"role": "system", "content": _system(ctx)},
                {"role": "user", "content": prompts.payload(task, remaining=_remaining(ctx))}]
    turn = 0
    while True:
        turn += 1
        reply = await ctx.call("main", messages, step=f"turn{turn}")
        if reply.error:
            return Outcome(reason=reply.error)
        messages.append({"role": "assistant", "content": reply.text})

        obj = parse_object(reply.text)
        if obj is None or set(obj) != {"action", "args"} or not isinstance(obj["args"], dict):
            observation = {"error": ENVELOPE_ERROR}
        elif obj["action"] == "submit":
            label = label_of(obj["args"])
            if label is not None:
                return Outcome(label, detail={"turns": turn})
            observation = {"error": SUBMIT_ERROR}
        else:
            observation = ctx.tool(obj["action"], obj["args"], step=f"turn{turn}")
        messages.append({"role": "user", "content": json.dumps(
            {"observation": observation, "remaining": _remaining(ctx)},
            ensure_ascii=False)})
