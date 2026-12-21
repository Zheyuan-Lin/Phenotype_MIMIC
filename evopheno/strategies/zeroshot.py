"""Z: one request, no tools, no repair, no resend."""

from .. import prompts
from ..core import parse_label
from ..task import Outcome


async def zeroshot(task, ctx):
    reply = await ctx.call("main", prompts.single("zeroshot", task, ctx.prompt_block),
                           step="Z")
    if reply.error:
        return Outcome(reason=reply.error)
    label = parse_label(reply.text)
    return Outcome(label, None if label is not None else "PARSE")
