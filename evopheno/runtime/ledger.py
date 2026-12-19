"""事件与预算记账 —— 规范 §2.5「调用、预算与事件日志」。

**只数实际发送。** 主模型发出搜索指令、工具本地执行、模型读取结果并提交,是
2 次模型请求 + 1 次工具调用,最终仍只有 1 个任务。区分三件常被混为一谈的事:

* `retry` 是**附加标记不是额外发送** —— 重发本身已经是一次 model 事件,
  retries 是 requests 的子集,不另加。
* `submit` 是**本地动作**,不是模型请求。
* 缓存命中记本地事件,**实际请求数为零**。

汇总只数实际发送,**不能用事件行数代替请求数**(§4.1)。

按审查 2026-12-18 补的四条:`event_id` 去重、`request_id` 唯一关联一次真实发送、
只有系统协调者能写任务级失败、终态之后不得**新发**请求(终态前已发的迟到回包
照常入账)。
"""

import collections

from ..contract import FINAL_STATES, TERMINAL_REASONS, fail

#: 可记的事件类型。未知类型即报错 —— 悄悄跳过会让"没记上"伪装成"没发生"。
EVENT_KINDS = ("model", "tool", "submit", "timeout", "blocked_by_cap",
               "terminal_failure", "child_result", "restart",
               "read_existing_commit", "cache_hit")

#: 技术失败的原因码,与模型 Unknown 分开编码(§2.3)。
TECHNICAL_REASONS = ("TIMEOUT", "CONTEXT_LOSS", "BUDGET")

#: 允许提交的角色。子任务只能返回意见,终态只由父任务写。
SUBMIT_ACTORS = ("parent",)

#: 允许写任务级失败的角色。`None` 表示系统协调者,不是某个分支。
FAILURE_ACTORS = (None, "system")


def replay(events, request_cap):
    """重放一个任务的事件流,返回计数与唯一终态。

    Args:
        events: 事件序列,每条含 `kind`。
        request_cap: 本任务及**全部子任务共享**的模型请求上限。
    """
    count = collections.Counter()
    seen_events, seen_requests = set(), set()
    terminal = None
    committed = False

    for position, event in enumerate(events, 1):
        kind = event.get("kind")
        if kind not in EVENT_KINDS:
            fail(f"第 {position} 条事件类型未知:{kind!r}")

        event_id = event.get("event_id")
        if event_id is not None:
            if event_id in seen_events:
                fail(f"第 {position} 条 event_id 重复:{event_id!r}")
            seen_events.add(event_id)

        if kind == "model":
            if committed:
                fail(f"第 {position} 条:终态之后不得新发模型请求 —— "
                     "终态前已发的迟到回包走 child_result,不是新的一次发送")
            request_id = event.get("request_id")
            if request_id is None:
                fail(f"第 {position} 条模型请求缺 request_id —— "
                     "它是与一次真实发送的唯一关联")
            if request_id in seen_requests:
                fail(f"第 {position} 条 request_id 重复:{request_id!r};"
                     "重发要保留 step_id 并换新的 request_id")
            seen_requests.add(request_id)
            if count["requests"] >= request_cap:
                fail(f"第 {position} 条模型请求超出上限 {request_cap},"
                     "应先记 blocked_by_cap —— 所有分支共享预算,不能靠委派绕开")
            count["requests"] += 1
            if event.get("role") == "child":
                count["child_requests"] += 1
            if event.get("retry"):
                count["retries"] += 1          # 子集,不加进 requests

        elif kind == "tool":
            if committed:
                fail(f"第 {position} 条:终态之后不得再派发工具 —— "
                     "终态后只收此前已发请求的回包、取消或费用调整")
            count["tool_calls"] += 1

        elif kind == "cache_hit":
            if committed:
                fail(f"第 {position} 条:终态之后不得再有缓存命中")
            count["cache_hits"] += 1           # 本地事件,实际请求数为零

        elif kind == "submit":
            actor = event.get("actor")
            if actor not in SUBMIT_ACTORS:
                fail(f"第 {position} 条提交者 {actor!r} 不在 {list(SUBMIT_ACTORS)} 内"
                     " —— 子任务只能返回意见,终态由父任务写")
            if committed:
                fail(f"第 {position} 条:已有终态,不接受再次提交 —— 首个有效提交锁定该行")
            count["submission_attempts"] += 1
            outcome = event.get("outcome")
            if outcome in FINAL_STATES and outcome != "FAIL":
                terminal, committed = outcome, True
            elif outcome not in TERMINAL_REASONS:
                fail(f"第 {position} 条提交结果未知:{outcome!r} —— 既不是终态,"
                     f"也不是 {list(TERMINAL_REASONS)} 里的可修复错误")
            # 可修复的合同错误只是事件,不写终态

        elif kind == "terminal_failure":
            actor = event.get("actor")
            if actor not in FAILURE_ACTORS:
                fail(f"第 {position} 条:{actor!r} 不能写任务级失败 —— "
                     "只有系统协调者可以")
            reason = event.get("reason")
            if reason not in TERMINAL_REASONS:
                fail(f"第 {position} 条技术失败原因非法:{reason!r},"
                     f"只允许 {list(TERMINAL_REASONS)}")
            if committed:
                fail(f"第 {position} 条:已有终态,不能再记技术失败")
            terminal, committed = "FAIL", True
            count["technical_failures"] += 1

        elif kind == "child_result":
            # 晚到的分支结果只进费用记录,不改终态(§1.2)
            count["late_child_results"] += bool(event.get("ignored"))

        elif kind == "read_existing_commit":
            # 崩溃恢复先查已提交结果。重放不重复计数,提交幂等。
            if not committed:
                fail(f"第 {position} 条:没有已提交结果可读")

    if terminal is None:
        fail("事件流没有产生终态 —— 评分前不得留 PENDING 或 RUNNING")

    return {"tasks": 1,
            "requests": count["requests"],
            "child_requests": count["child_requests"],
            "retries": count["retries"],
            "tool_calls": count["tool_calls"],
            "submission_attempts": count["submission_attempts"],
            "terminal_rows": 1,
            "final_state": terminal,
            "cache_hits": count["cache_hits"],
            "late_child_results": count["late_child_results"]}
