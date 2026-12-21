"""B2: two finished runs' predictions are the opinions; disagreement costs one request.

Agreement is accepted with no request. On disagreement the arbiter sees the note, the
definition and the two labels as anonymous readers in a seeded order (no model names,
no evidence). A FAIL opinion makes the task FAIL; there is no fallback.
"""

import hashlib

from .. import prompts
from ..core import parse_label
from ..task import Outcome


def _swap(seed, task):
    digest = hashlib.sha256(f"{seed}|{task.doc_key}|{task.phenotype}".encode()).digest()
    return digest[0] & 1 == 1


def arbitrate(opinions, seed):
    """opinions: {"primary": {key: "0"|"1"|"FAIL"}, "reviewer": {...}}."""
    async def run(task, ctx):
        key = (task.doc_key, task.phenotype)
        primary, reviewer = opinions["primary"][key], opinions["reviewer"][key]
        trace = {"primary": primary, "reviewer": reviewer}
        if primary == "FAIL":
            return Outcome(reason="PRIMARY_FAILED", detail=trace)
        if reviewer == "FAIL":
            return Outcome(reason="REVIEW_FAILED", detail=trace)
        if primary == reviewer:
            return Outcome(int(primary), detail={**trace, "path": "agree"})

        order = ["reviewer", "primary"] if _swap(seed, task) else ["primary", "reviewer"]
        readers = [{"reader": name, "label": int(trace[role])}
                   for name, role in zip("AB", order)]
        reply = await ctx.call("main", prompts.single("adjudicate", task, ctx.prompt_block,
                                                      readers=readers), step="adjudicate")
        final = None if reply.error else parse_label(reply.text)
        trace.update(path="adjudicate", order=order, adjudication=final, informed=True)
        if final is None:
            return Outcome(reason=reply.error or "ADJUDICATION_FAILED", detail=trace)
        return Outcome(final, detail=trace)
    return run
