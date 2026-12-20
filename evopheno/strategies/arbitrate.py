"""B2 · 缓存意见仲裁 —— 两份已完成运行的预测作为两个独立意见,只在分歧时发一次请求。

一致:直接采纳,不发请求。分歧:仲裁者读原文、定义和两个匿名标签(顺序按种子与键
确定性打乱,不含模型名、不含证据),作知情裁决。任一意见是 FAIL 时整项记 FAIL,
不回退到另一方 —— 与复核失败的登记政策一致。
"""

import hashlib

from .. import prompts
from ..core import parse_label
from ..task import Outcome


def _swap(seed, task):
    digest = hashlib.sha256(f"{seed}|{task.doc_key}|{task.phenotype}".encode()).digest()
    return digest[0] & 1 == 1


def arbitrate(opinions, seed):
    """opinions: {"primary": {键: "0"|"1"|"FAIL"}, "reviewer": {…}}。"""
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
