"""D 与 V0 执行器 —— 规范 v1.1 §05。

两条路径**共用同一输入起点**(§05.2):同样的定义、同样带行号的原文、同样的输出
规则。差别只有三处 —— V0 多一段工具说明、可自主多轮、可在预算内修复;D 一次
直接作答,适配器把回复封装为 submit,**失败不再另问模型**。

D 不是历史上的多标签 zero-shot。它是受同一证据合同约束的直接对照 —— 所以
「D 对部分阅读不能用 NO_MENTION」不是额外限制,而是同一条合同落在两边。

**禁止捷径**(§05.4):模型不能按预计能否得分决定是否记录任务;多次草稿只保留
一个终态;不得事后按金标选草稿、截断运行或删除失败。本文件任何地方都读不到金标。
"""

from ..contract import fail
from ..skills import prompts

#: 工具名 -> 工作区方法。网关解析出的动作先在这里验名称与权限(§05.3 第 2 步)。
TOOL_CALLS = {
    "read_definition": lambda ws, args: ws.read_definition(),
    "read_note": lambda ws, args: ws.read_note(**args),
    "search_note": lambda ws, args: ws.search_note(**args),
    "read_context": lambda ws, args: ws.read_context(**args),
    "record_evidence": lambda ws, args: ws.record_evidence(**args),
}


def _coverage_word(ws):
    return "FULL" if ws.coverage()["complete"] else "PARTIAL"


def _initial_view(ws, *, truncated=False):
    """共同起点:能放全文就给全文(§05.2「长文默认策略」)。

    网关在模板渲染后才知道实际发出去了什么,所以 verified 由 confirm_sent 回填;
    这里给的 `truncated` 是调用方从回执里读到的状态,**未知就别声称已读**。
    """
    page = ws.read_note()
    ws.confirm_sent([u["id"] for u in page["units"]], truncated=truncated)
    return page["units"]


def _finish(ws, scheduler, task_key, result, *, reason=None):
    """唯一终态。合同错误**能出表**,不改记成技术码也不删行(§02.2)。"""
    if result is None:
        return scheduler.commit(task_key, "FAIL", reason=reason or "TIMEOUT")
    if result["final_state"] == "FAIL":
        return scheduler.commit(task_key, "FAIL", reason=result["error_code"])
    return scheduler.commit(task_key, result["final_state"])


def run_direct(ws, gateway, budget, scheduler, task_key, *, truncated=False):
    """D · 直接回答 —— 一次判断,不调工具,失败不再另问模型(§05.2)。"""
    units = _initial_view(ws, truncated=truncated)
    system = prompts.system_for("direct")
    user = prompts.payload(ws.read_definition(), units, _coverage_word(ws))
    allowed = prompts.ALLOWED_ACTIONS["direct"]

    action, error, receipt = gateway.send(
        task_key=task_key, system=system, user=user, allowed_actions=allowed,
        budget=budget, branch_id="D", step_id=1)
    if error in ("TIMEOUT", "CONTEXT_LOSS"):
        return _finish(ws, scheduler, task_key, None, reason=error), receipt
    if action is None:
        # 结构错误在 D 上就是终态 —— 不做模型语义修复(§04.4)
        return scheduler.commit(task_key, "FAIL", reason="SCHEMA"), receipt
    result = ws.submit(action["args"], repairable=False)
    return _finish(ws, scheduler, task_key, result), receipt


def run_agent(ws, gateway, budget, scheduler, task_key, *, truncated=False,
              max_steps=12, repair_attempts=1, review_enabled=False):
    """V0 · 基础 Agent —— 自主选择读取、搜索、记录、复核、修正和提交(§05.3)。

    可修复失败**只返回错误码与改格式所需的信息,不透露正确标签**。
    """
    units = _initial_view(ws, truncated=truncated)
    system = prompts.system_for("agent")
    base_payload = prompts.payload(ws.read_definition(), units, _coverage_word(ws))
    allowed = tuple(a for a in prompts.ALLOWED_ACTIONS["agent"]
                    if review_enabled or a != "review")

    feedback, repairs, last_error = None, 0, None
    for step in range(1, max_steps + 1):
        notice = prompts.turn_notice(budget.remaining(), ws.spans()["included"],
                                     allowed)
        user = base_payload + "\n" + notice + (f"\n{feedback}" if feedback else "")
        action, error, receipt = gateway.send(
            task_key=task_key, system=system, user=user, allowed_actions=allowed,
            budget=budget, branch_id="V0", step_id=step)

        if error in ("TIMEOUT", "CONTEXT_LOSS"):
            return _finish(ws, scheduler, task_key, None, reason=error), receipt
        if action is None:
            last_error = "SCHEMA"
            if repairs >= repair_attempts:
                return scheduler.commit(task_key, "FAIL", reason="SCHEMA"), receipt
            repairs += 1
            feedback = _repair_notice("SCHEMA")
            continue

        name, args = action["action"], action["args"]
        if name == "submit":
            final = repairs >= repair_attempts
            result = ws.submit(args, repairable=not final)
            if result["terminal"]:
                return _finish(ws, scheduler, task_key, result), receipt
            # 可修复:只给错误码,不给正确标签
            repairs += 1
            last_error = result["error_code"]
            feedback = _repair_notice(result["error_code"])
            continue

        if name == "review":
            feedback = _run_review(ws, gateway, budget, task_key, args, step)
            continue

        try:
            observation = TOOL_CALLS[name](ws, args)
        except KeyError:
            return scheduler.commit(task_key, "FAIL", reason="SCHEMA"), receipt
        except Exception as err:                       # 工具参数非法 = 可修复
            if repairs >= repair_attempts:
                return scheduler.commit(task_key, "FAIL", reason="SCHEMA"), receipt
            repairs += 1
            feedback = _repair_notice("SCHEMA", str(err)[:120])
            continue
        feedback = _observation_notice(name, observation)

    # 步数耗尽且没有有效提交 —— 系统以登记的原因结束,**不转 UNKNOWN**(§04.4)
    return scheduler.commit(task_key, "FAIL",
                            reason=last_error or "BUDGET"), None


def _run_review(ws, gateway, budget, task_key, args, step):
    """S6 子分支:只读 S1–S4,终止动作 `return_review`,无提交权(§05.3 第 3 步)。"""
    branch = ws.review(args.get("question", ""), args.get("evidence_ids", ()))
    system = prompts.system_for("review")
    user = prompts.payload(ws.read_definition(), [], _coverage_word(ws),
                           extra={"question": branch.question})
    action, error, _ = gateway.send(
        task_key=task_key, system=system, user=user,
        allowed_actions=prompts.ALLOWED_ACTIONS["review"], budget=budget,
        branch_id=f"review-{step}", step_id=step)
    # 子任务故障只返回父任务,**不强制终止整项**(§02.4)
    if error or action is None or action["action"] != "return_review":
        return _observation_notice("review", {"status": "unavailable"})
    opinion = branch.return_review(action["args"].get("finding"),
                                   action["args"].get("evidence", ()))
    record = ws.accept_review(opinion["finding"], opinion["evidence"])
    return _observation_notice("review", record)


def _repair_notice(code, detail=None):
    """只说哪里不合格,**不说正确答案是什么**。"""
    body = {"validation_error": code,
            "hint": "correct the proposal format or citation and resubmit"}
    if detail:
        body["detail"] = detail
    return prompts.json.dumps(body, ensure_ascii=False, sort_keys=True,
                             separators=(",", ":"))


def _observation_notice(tool, observation):
    return prompts.json.dumps({"tool": tool, "result": observation},
                              ensure_ascii=False, sort_keys=True,
                              separators=(",", ":"), default=str)
