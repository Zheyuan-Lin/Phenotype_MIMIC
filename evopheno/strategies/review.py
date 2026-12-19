"""独立复核 —— docs 04「独立复核的假设」。

先保存初判;复核者在独立上下文里读同一份原文和定义,**看不到初判**。一致即结束;
分歧按预先登记的方式裁决:`reviewer` 采纳复核答案,`adjudicate` 另开一次
知情裁决(标记为 informed)。初判、复核、裁决各自留痕并计费。

复核或裁决本身失败(超时、截断、无法解析)时,整项记 FAIL,**不回退到初判**——
这是本项目登记的恢复政策,也就不存在“查金标决定是否回退”的空间。
"""

from .. import prompts
from ..core import parse_label
from ..task import Outcome


async def _read(ctx, role_key, role, task, step, **extra):
    reply = await ctx.call(role_key, prompts.single(role, task, **extra), step=step)
    return None if reply.error else parse_label(reply.text)


def with_review(base, review):
    async def run(task, ctx):
        first = await base(task, ctx)
        if first.label is None:
            return first
        trace = {"initial": first.label}

        second = await _read(ctx, review.role, "review", task, "review")
        trace["review"] = second
        if second is None:
            return Outcome(reason="REVIEW_FAILED", detail=trace)
        if second == first.label:
            return Outcome(first.label, detail={**trace, "path": "agree"})
        if review.on_disagree == "reviewer":
            return Outcome(second, detail={**trace, "path": "reviewer"})

        final = await _read(ctx, "adjudicator", "adjudicate", task, "adjudicate",
                            labels=[first.label, second])
        trace.update(adjudication=final, informed=True)
        if final is None:
            return Outcome(reason="ADJUDICATION_FAILED", detail=trace)
        return Outcome(final, detail={**trace, "path": "adjudicate"})
    return run
