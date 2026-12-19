"""D 与 V0 执行器 —— 规范 v1.1 §05。

两条路径**共用同一输入起点**(§05.2):同样的定义、同样带行号的原文、同样的输出
规则。差别只有三处 —— V0 多一段工具说明、可自主多轮、可在预算内修复;D 一次
直接作答,适配器把回复封装为 submit,**失败不再另问模型**。

D 不是历史上的多标签 zero-shot。它是受同一证据合同约束的直接对照 —— 所以
「D 对部分阅读不能用 NO_MENTION」不是额外限制,而是同一条合同落在两边。

**禁止捷径**(§05.4):模型不能按预计能否得分决定是否记录任务;多次草稿只保留
一个终态;不得事后按金标选草稿、截断运行或删除失败。本文件任何地方都读不到金标。
"""

from ..contract import DataError, fail
from ..skills import prompts
from . import adapters
from .gateway import ConfigurationBlocked

#: 工具名 -> 工作区方法。网关解析出的动作先在这里验名称与权限(§05.3 第 2 步)。
#:
#: **参数按白名单转发**,不是 `**args` 直灌 —— `charged` 与 `page_size` 是运行时
#: 的内部开关,模型传 `{"charged": false}` 就能把 tool_steps 的上限整个绕开
#: (code review 2026-12-19)。白名单取自 adapters.TOOL_SCHEMAS。
TOOL_CALLS = {
    "read_definition": lambda ws, args: ws.read_definition(),
    "read_note": lambda ws, args: ws.read_note(unit_ids=args.get("unit_ids"),
                                               cursor=args.get("cursor")),
    "search_note": lambda ws, args: ws.search_note(args["queries"],
                                                   cursor=args.get("cursor")),
    "read_context": lambda ws, args: ws.read_context(args["anchor"],
                                                     radius=args.get("radius", 1)),
    "record_evidence": lambda ws, args: ws.record_evidence(
        args["unit"], args["quote"], args["role"],
        when=args.get("when"), subject=args.get("subject")),
    # S8–S10。只有 `a0` 角色拿得到这三项(`prompts.ALLOWED_ACTIONS`),而具体
    # 哪几项发给模型由 Policy 再裁一刀 —— V0 的可用动作一个没变。
    "discover_evidence": lambda ws, args: ws.discover_evidence(
        args["concepts"], **({"page_size": args["page_size"]}
                             if "page_size" in args else {})),
    "analyze_events": lambda ws, args: ws.analyze_events(args["items"]),
    "verify_criteria": lambda ws, args: ws.verify_criteria(
        args.get("claims", ())),
}


def _checked_args(name, args):
    """动作参数只允许 schema 里声明的键(§06「额外键按 SCHEMA 拒绝」)。"""
    allowed = set(adapters.TOOL_SCHEMAS.get(name, {}))
    stray = sorted(set(args) - allowed)
    if stray:
        fail(f"{name} 收到 schema 之外的参数 {stray} —— 运行时的内部开关"
             "(charged、page_size)不受模型控制")
    return args


def _request_coverage(ws, units):
    """**本次请求带了什么** —— 发送前就知道,与网关确认无关。"""
    carried = {u["id"] for u in units}
    everything = {u["id"] for u in ws.catalogue()}
    return "FULL" if everything and carried == everything else "PARTIAL"


def _confirmed_coverage(ws):
    """**此前已确认送达且未截断的范围**。首轮必然是 NONE。"""
    spans = ws.spans()["verified"]
    if not spans:
        return "NONE"
    return "FULL" if ws.coverage()["complete"] else "PARTIAL"


def _evidence_digest(ws):
    """每轮重新呈现有界证据表与未解决条件(审查 2026-12-19)。

    原先证据只在 record_evidence 那一轮的观察里出现过一次,第三轮的提示里
    E0001 就不见了 —— 模型记得住行号却记不住自己登记过什么。
    """
    recorded = ws.evidence()
    if not recorded:
        return None
    return [{"evidence_id": e["evidence_id"], "unit": e["unit"],
             "quote": e["quote"], "role": e["role"],
             "when": e["when"], "subject": e["subject"]} for e in recorded]


#: 初屏的正文 token 预算。按 §05.2「两组共同可容纳的最小正文额度」——
#: D 与 V0 必须拿到**同一个**起始视图,否则两组看的根本不是同一段文本。
#: 真实小结中位约 2,900 token、最长约 8,400,所以默认放得下全文。
DEFAULT_CONTEXT_TOKENS = 12000

#: 粗折算:每 token 约 4 字节。只用来决定"放不放得下",不冒充精确计数。
BYTES_PER_TOKEN = 4

#: 每行在**渲染后**的固定开销:`{"unit":"L0001","text":"…"},` 的框架字符,
#: 外加 JSON 对转义字符的放大。实测 516 份 Build 小结,渲染后的载荷约为正文的
#: 1.6–2.0 倍(2026-12-19 的 T02 预检)。
LINE_OVERHEAD_BYTES = 28

#: 系统提示 + 定义卡 + 外层结构的固定开销,按最长的一张卡取。
FRAME_BYTES = 4096


def _initial_view(ws, *, context_tokens=DEFAULT_CONTEXT_TOKENS):
    """共同起点:能放全文就给全文(§05.2「长文默认策略」)。

    视图大小按 **token 预算**定,不按行数。固定 40 行的上限曾经让 1,388 份真实
    小结**全部**到不了 FULL 覆盖(最短的也有 98 行),于是 D 永远用不了
    `NO_MENTION` 而 V0 可以翻页补读 —— 两组的可达状态不同,比较就不成立。

    **不在这里 confirm_sent。** 发送之前就把整页标成已核实,会让一次超时也留下
    "已读"的记录(审查 2026-12-18)。可见性只能从**回执**来。

    首屏由系统提供,不计工具步(§02.3)。
    """
    # 先只问有哪些单元、多大,**不登记可见性**。原先用 read_note 取全量再裁剪
    # 返回值,而 read_note 的副作用已经把全集标成 included,于是预算对每轮重算
    # 视图的 V0 完全失效(code review 2026-12-19)。
    catalogue = ws.catalogue()
    # **按渲染后的载荷算,不按正文字节算。** 原先只数正文长度,而真正占端点上下文
    # 的是渲染后的 JSON:每行多出行号、引号和分隔符,整体约为正文的 1.6–2.0 倍。
    # 于是 8k 的 context_tokens 下 8,256 个任务一个都不截断,实际载荷却到 14k token
    # —— 覆盖写着 FULL,服务端却会静默截尾,`NO_MENTION` 就凭一段没看全的正文
    # 拿到 NEG(2026-12-19 的 T02 预检;验收项 T01「未知时不能宣称全文」)。
    budget_bytes = context_tokens * BYTES_PER_TOKEN - FRAME_BYTES
    if budget_bytes <= 0:
        fail(f"context_tokens={context_tokens} 连系统提示和定义卡都放不下 —— "
             "这不是一次任务失败,是配置错误")
    spent, keep = 0, []
    for unit in catalogue:
        size = unit["end"] - unit["start"] + LINE_OVERHEAD_BYTES
        if keep and spent + size > budget_bytes:
            break          # 放不下就给**共同的固定首屏**,未读范围照常暴露(§05.2)
        keep.append(unit["id"])
        spent += size
    ws.include(keep)
    return ws.read_note(keep, page_size=len(keep), charged=False)["units"]


def _view_units(ws):
    """当前可见的全部单元,**每轮重算**。

    原先只在开头算一次,之后只追加最近一次观察,于是工具读到的正文在提交那一轮
    已经不在载荷里了 —— 引用的行号还在,内容却没法复查(审查 2026-12-18)。
    """
    included = ws.spans()["included"]
    if not included:
        return []
    # **不分页。** 分页上限属于面向模型的 S2 工具,不属于内部视图重算 ——
    # 按 40 截断会把工具刚读到的第 41 行挡在载荷外,于是它永远核实不了
    # (审查 2026-12-18:第 41 行进了下一个请求却始终 unverified)。
    return ws.read_note(included, page_size=len(included), charged=False)["units"]


def _send(ws, gateway, budget, *, system, user, allowed, task_key, branch_id,
          step_id, view_ids):
    """发一次,并**从回执**回填可见性。

    截断状态未知时 `confirm_sent` 自己会拒绝记 verified,所以这里照传即可。
    """
    action, error, receipt = gateway.send(
        task_key=task_key, system=system, user=user, allowed_actions=allowed,
        budget=budget, branch_id=branch_id, step_id=step_id,
        input_spans=[(u["start"], u["end"]) for u in _view_units(ws)])
    if receipt.get("truncated") is False:
        ws.confirm_sent(view_ids, truncated=False)
    return action, error, receipt


def _finish(ws, scheduler, task_key, result, *, reason=None):
    """唯一终态。合同错误**能出表**,不改记成技术码也不删行(§02.2)。"""
    if result is None:
        return scheduler.commit(task_key, "FAIL", reason=reason or "TIMEOUT")
    if result["final_state"] == "FAIL":
        return scheduler.commit(task_key, "FAIL", reason=result["error_code"])
    return scheduler.commit(task_key, result["final_state"])


def _check_budget(ws, budget, task_key):
    """循环收到的预算必须**就是工作区登记的那一份**。

    探针传了另一个 Budget,于是实发 1 次、登记 0 次 —— 成本与算力约束无从复核
    (审查 2026-12-19)。§02.3:整个任务只有一份额度。
    """
    registered = getattr(ws, "_budget", None)
    if registered is not None and budget is not registered:
        fail(f"{task_key[0]}/{task_key[1]} 的预算与工作区登记的不是同一份 —— "
             "整个任务只有一份额度,另传一份会让实发与记账对不上")
    return budget


def _terminal_on_exhaustion(scheduler, task_key, err):
    """资源耗尽是**任务局部失败**,写一行 FAIL(BUDGET),不让异常逃出循环。

    原先预算 DataError 直接穿出去,调度器停在 RUNNING 且没有审计行 —— 下游
    只能看到一条缺失的预测,而缺行是数据错误,不许事后补成 FAIL(审查 2026-12-18)。
    """
    reason = "BUDGET" if "预算耗尽" in str(err) else "CONTEXT_LOSS"
    return scheduler.commit(task_key, "FAIL", reason=reason)


def run_zeroshot(ws, gateway, budget, scheduler, task_key, *,
                 context_tokens=DEFAULT_CONTEXT_TOKENS):
    """Z · 零样本 —— **只要标签**,不要引文,一次发送,不修复。

    Z 与 D 的区别不是提示词措辞,是**输出合同**:

    | | Z | D |
    |---|---|---|
    | 输出 | 仅 `label` | `label` + `basis` + `evidence` |
    | 逐字引文 | 否 | 是 |
    | 可能的失败 | 只有解析失败 | 解析失败 **+ 引文格式失败** |

    这件事要紧,是因为 D 的引文要求会把"抄错一个空格"记成一次任务失败,于是
    Z 作为基线时,它与 A0 的差里混着格式失败而不只是临床判断(实验设计 2026-12-19)。
    D 保留作辅助对照(同一份正文、同一张卡、多一道证据约束),不再充当 Z。

    **截断不给标签。** Z 没有引文可查,唯一能确保它看过全文的就是本次请求确实
    带了全文;带不全就记 FAIL(CONTEXT_LOSS),不接受那个临床标签(验收项 T04)。
    """
    _check_budget(ws, budget, task_key)
    units = _initial_view(ws, context_tokens=context_tokens)
    coverage = _request_coverage(ws, units)
    system = prompts.system_for("zeroshot")
    user = prompts.payload(ws.read_definition(), units, coverage,
                           confirmed_coverage=_confirmed_coverage(ws))

    try:
        action, error, receipt = _send(
            ws, gateway, budget, system=system, user=user,
            allowed=prompts.ALLOWED_ACTIONS["zeroshot"], task_key=task_key,
            branch_id="Z", step_id=1, view_ids=[u["id"] for u in units])
    except ConfigurationBlocked:
        raise
    except DataError as err:
        return _terminal_on_exhaustion(scheduler, task_key, err), None

    if error in ("TIMEOUT", "CONTEXT_LOSS"):
        return _finish(ws, scheduler, task_key, None, reason=error), receipt
    if action is None:
        return scheduler.commit(task_key, "FAIL", reason="SCHEMA"), receipt
    result = ws.submit_label(action["args"], request_coverage=coverage)
    return _finish(ws, scheduler, task_key, result), receipt


def run_direct(ws, gateway, budget, scheduler, task_key, *,
               context_tokens=DEFAULT_CONTEXT_TOKENS):
    """D · 直接回答 —— 一次判断,不调工具,失败不再另问模型(§05.2)。"""
    _check_budget(ws, budget, task_key)
    units = _initial_view(ws, context_tokens=context_tokens)
    system = prompts.system_for("direct")
    user = prompts.payload(ws.read_definition(), units,
                           _request_coverage(ws, units),
                           confirmed_coverage=_confirmed_coverage(ws))
    allowed = prompts.ALLOWED_ACTIONS["direct"]

    try:
        action, error, receipt = _send(
            ws, gateway, budget, system=system, user=user, allowed=allowed,
            task_key=task_key, branch_id="D", step_id=1,
            view_ids=[u["id"] for u in units])
    except ConfigurationBlocked:
        raise                                  # 配置问题不是一次任务失败
    except DataError as err:
        return _terminal_on_exhaustion(scheduler, task_key, err), None

    if error in ("TIMEOUT", "CONTEXT_LOSS"):
        return _finish(ws, scheduler, task_key, None, reason=error), receipt
    if action is None:
        # 结构错误在 D 上就是终态 —— 不做模型语义修复(§04.4)
        return scheduler.commit(task_key, "FAIL", reason="SCHEMA"), receipt
    result = ws.submit(action["args"], repairable=False)
    return _finish(ws, scheduler, task_key, result), receipt


def run_agent(ws, gateway, budget, scheduler, task_key, *,
              max_steps=12, repair_attempts=1, review_enabled=False,
              context_tokens=DEFAULT_CONTEXT_TOKENS):
    """V0 · 基础 Agent —— 自主选择读取、搜索、记录、复核、修正和提交(§05.3)。

    可修复失败**只返回错误码与改格式所需的信息,不透露正确标签**。
    """
    _check_budget(ws, budget, task_key)
    _initial_view(ws, context_tokens=context_tokens)
    system = prompts.system_for("agent")
    allowed = tuple(a for a in prompts.ALLOWED_ACTIONS["agent"]
                    if review_enabled or a != "review")

    feedback, repairs, last_error = None, 0, None
    for step in range(1, max_steps + 1):
        # 每轮重算视图,工具读到的正文才会留在载荷里供提交时复查(§03.3 第 4 条)
        units = _view_units(ws)
        notice = prompts.turn_notice(budget.remaining(), ws.spans()["included"],
                                     allowed, evidence=_evidence_digest(ws))
        user = (prompts.payload(ws.read_definition(), units,
                               _request_coverage(ws, units),
                               confirmed_coverage=_confirmed_coverage(ws))
                + "\n" + notice + (f"\n{feedback}" if feedback else ""))
        try:
            action, error, receipt = _send(
                ws, gateway, budget, system=system, user=user, allowed=allowed,
                task_key=task_key, branch_id="V0", step_id=step,
                view_ids=[u["id"] for u in units])
        except ConfigurationBlocked:
            raise
        except DataError as err:
            return _terminal_on_exhaustion(scheduler, task_key, err), None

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
            # 子任务故障只返回父任务,**不强制终止整项**(§02.4)—— 所以复核里的
            # 任何 DataError 都不该穿出循环把任务停在 RUNNING
            # (code review 2026-12-19:非法 finding 会让审计表一行都没有)。
            try:
                feedback = _run_review(ws, gateway, budget, task_key, args, step)
            except ConfigurationBlocked:
                raise
            except DataError as err:
                if "预算耗尽" in str(err):
                    return _terminal_on_exhaustion(scheduler, task_key, err), receipt
                feedback = _observation_notice(
                    "review", {"status": "rejected", "reason": str(err)[:120]})
            continue

        if name not in TOOL_CALLS:
            return scheduler.commit(task_key, "FAIL", reason="SCHEMA"), receipt
        try:
            observation = TOOL_CALLS[name](ws, _checked_args(name, args))
        except DataError as err:
            if "预算耗尽" in str(err):               # 工具步耗尽也是任务局部失败
                return _terminal_on_exhaustion(scheduler, task_key, err), receipt
            if repairs >= repair_attempts:
                return scheduler.commit(task_key, "FAIL", reason="SCHEMA"), receipt
            repairs += 1
            feedback = _repair_notice("SCHEMA", str(err)[:120])
            continue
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


def run_a0(ws, gateway, budget, scheduler, task_key, *, policy,
           context_tokens=DEFAULT_CONTEXT_TOKENS):
    """A0 · 人工设计的高级基线 —— 基础工具 + S8/S9/S10,动作由 Policy 裁定。

    **与 V0 是两条路径,不是同一条加开关。** `run_agent` 一个字不动,继续做工程
    诊断对照 —— 照审查对 Z 的同一条处置(「新增 run_zero,不把 run_direct 改名
    冒充 Z」)。

    **A0 与 A1 都走这里。** 两者共用 `a0` 角色与这一个执行器,差别全在传进来的
    `policy` 上:策略只能裁剪高级技能、改提示段和步数,碰不到定义、裁判、权限或
    预算(见 `policy.FORBIDDEN_POLICY_KEYS`)。消融臂同理 —— `A0-Base` 到
    `A0-Full` 是五份预注册策略,不是五套运行时。

    没有 `review`:S6 首版仍关闭。
    """
    _check_budget(ws, budget, task_key)
    _initial_view(ws, context_tokens=context_tokens)
    system = policy.system()
    allowed = policy.allowed_actions

    feedback, repairs, last_error = None, 0, None
    for step in range(1, policy.max_steps + 1):
        units = _view_units(ws)
        # 证据表、事件表、条件矩阵**每轮重呈**。少呈一张,模型下一轮就只能凭
        # 印象引用自己填过的东西(审查 2026-12-19 在证据表上记过同一件事)。
        notice = prompts.turn_notice(
            budget.remaining(), ws.spans()["included"], allowed,
            evidence=_evidence_digest(ws), events=ws.events(),
            criteria=ws.criteria_claims())
        user = (prompts.payload(ws.read_definition(), units,
                               _request_coverage(ws, units),
                               confirmed_coverage=_confirmed_coverage(ws))
                + "\n" + notice + (f"\n{feedback}" if feedback else ""))
        try:
            action, error, receipt = _send(
                ws, gateway, budget, system=system, user=user, allowed=allowed,
                task_key=task_key, branch_id="A0", step_id=step,
                view_ids=[u["id"] for u in units])
        except ConfigurationBlocked:
            raise
        except DataError as err:
            return _terminal_on_exhaustion(scheduler, task_key, err), None

        if error in ("TIMEOUT", "CONTEXT_LOSS"):
            return _finish(ws, scheduler, task_key, None, reason=error), receipt
        if action is None:
            last_error = "SCHEMA"
            if repairs >= policy.repair_attempts:
                return scheduler.commit(task_key, "FAIL", reason="SCHEMA"), receipt
            repairs += 1
            feedback = _repair_notice("SCHEMA")
            continue

        name, args = action["action"], action["args"]
        if name == "submit":
            final = repairs >= policy.repair_attempts
            result = ws.submit(args, repairable=not final)
            if result["terminal"]:
                return _finish(ws, scheduler, task_key, result), receipt
            repairs += 1
            last_error = result["error_code"]
            feedback = _repair_notice(result["error_code"])
            continue

        # 策略没启用的技能走到这里就是 SCHEMA —— 网关已按 allowed 过滤过一道,
        # 这是第二道。两道都要:**能不能用**不该由任何一处单独说了算。
        if name not in TOOL_CALLS or name not in allowed:
            return scheduler.commit(task_key, "FAIL", reason="SCHEMA"), receipt
        try:
            observation = TOOL_CALLS[name](ws, _checked_args(name, args))
        except DataError as err:
            if "预算耗尽" in str(err):
                return _terminal_on_exhaustion(scheduler, task_key, err), receipt
            if repairs >= policy.repair_attempts:
                return scheduler.commit(task_key, "FAIL", reason="SCHEMA"), receipt
            repairs += 1
            feedback = _repair_notice("SCHEMA", str(err)[:120])
            continue
        except Exception as err:
            if repairs >= policy.repair_attempts:
                return scheduler.commit(task_key, "FAIL", reason="SCHEMA"), receipt
            repairs += 1
            feedback = _repair_notice("SCHEMA", str(err)[:120])
            continue
        feedback = _observation_notice(name, observation)

    return scheduler.commit(task_key, "FAIL",
                            reason=last_error or "BUDGET"), None


def _run_review(ws, gateway, budget, task_key, args, step):
    """S6 子分支:只读 S1–S4,终止动作 `return_review`,无提交权(§05.3 第 3 步)。"""
    branch = ws.review(args.get("question", ""), args.get("evidence_ids", ()))
    system = prompts.system_for("review")
    # 分支拿到的是**它自己**的首屏,不是父任务的视野
    branch_units = branch.read_note(charged=False)["units"]
    user = prompts.payload(ws.read_definition(), branch_units,
                           _request_coverage(branch._view, branch_units),
                           extra={"question": branch.question})
    action, error, _ = gateway.send(
        task_key=task_key, system=system, user=user,
        allowed_actions=prompts.ALLOWED_ACTIONS["review"], budget=budget,
        branch_id=f"review-{step}", step_id=step,
        input_spans=[(u["start"], u["end"]) for u in branch_units])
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
