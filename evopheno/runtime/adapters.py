"""服务适配 —— 规范 v1.1 §04.2「按运行冻结 native_tools 或 json_action 适配模式」。

两种模式**必须输出同一动作枚举**。调用方拿到的始终是一个待校验的动作,不关心
背后是 chat 还是 completions、是原生工具调用还是 JSON 外壳。

**提示词的包法本身就是模板。** completions 接口没有服务端聊天模板,两段怎么拼
由这里决定,所以 `template_id` 必须记进 run_manifest —— 换了包法就是换了模板,
结果不可比。
"""

import json
import re

from ..contract import fail

#: 适配模式(§04.2)。
ADAPTER_MODES = ("json_action", "native_tools")

#: 服务接口种类。vLLM 的 OpenAI 兼容服务两者都开,但同一模型未必两者都适用。
API_KINDS = ("chat", "completions")

#: 动作枚举。两种模式殊途同归到这里(§04.2、§06)。
ACTIONS = ("read_definition", "read_note", "search_note", "read_context",
           "record_evidence", "review", "submit", "return_review",
           # S8–S10,A0 专有。V0 的白名单里没有它们,所以同一个枚举里多三项
           # 不会让 V0 的可用动作变多 —— 可用性由 ALLOWED_ACTIONS 按角色决定。
           "discover_evidence", "analyze_events", "verify_criteria")

def _no_duplicate_keys(pairs):
    """json.loads 的 object_pairs_hook:**重复键一律拒绝**。

    默认行为是"后者覆盖前者",于是 `{"action":"submit","action":"read_note"}`
    会被静默读成 read_note(审查 2026-12-18)。两个 action 哪个算数不该由
    解析器的实现细节决定。
    """
    seen = {}
    for key, value in pairs:
        if key in seen:
            raise ValueError(f"duplicate key {key!r}")
        seen[key] = value
    return seen


#: 整段回复被一个代码围栏包住时的形状。语言标记可有可无。
_FENCE = re.compile(r"\A```[A-Za-z0-9_+-]*[ \t]*\r?\n(.*)\r?\n?```\Z",
                    re.DOTALL)


def unfence(text):
    """**整段**被一个代码围栏包住时剥掉它,否则原样返回。

    围栏是 markdown 的传输外壳,不是解释 —— 剥掉它是无歧义的还原,
    与"从散文里猜标签"(验收项 T03 禁止的那件事)不是一回事:围栏外面不能有
    任何非空白内容,有就不剥,照样按 SCHEMA 拒。

    不做这一步的后果是实打实的:gemma、llama 这类即便被要求不要 markdown
    也惯于把 JSON 包进 ```json,于是整轮 8,256 个任务会**全部**记成 FAIL,
    而那是外壳问题,不是模型答错(2026-12-19 对端点文档的复查)。
    """
    stripped = (text or "").strip()
    found = _FENCE.match(stripped)
    return (found.group(1).strip(), True) if found else (stripped, False)


def _sole_object(text):
    """整段回复必须**恰好是一个 JSON 对象**,前后不能有散文。

    原先用正则在任意文本里捞第一个 `{...}`,于是"Maybe this? {…}"也能过
    (审查 2026-12-18)。模型在对象外面写的东西是未定义行为,不是动作。
    唯一的例外是整段代码围栏,见 `unfence`。
    """
    stripped, _ = unfence(text)
    if not stripped.startswith("{") or not stripped.endswith("}"):
        return None
    try:
        parsed = json.loads(stripped, object_pairs_hook=_no_duplicate_keys)
    except (json.JSONDecodeError, ValueError):
        return None
    return parsed if isinstance(parsed, dict) else None


#: 原生工具模式下给服务的工具签名。两种模式**输出同一动作枚举**,
#: 所以这里只描述参数,语义仍由 03 §2 的工具协议定义。
TOOL_SCHEMAS = {
    "read_definition": {},
    "read_note": {"unit_ids": "array", "cursor": "string"},
    "search_note": {"queries": "array", "cursor": "integer"},
    "read_context": {"anchor": "string", "radius": "integer"},
    # `when` 与 `subject` 是 §03.2 明列的 S5 可选参数。上一轮加参数白名单时
    # 漏了它们,于是合同允许的调用被当成越权拒绝(审查 2026-12-19)。
    "record_evidence": {"unit": "string", "quote": "string", "role": "string",
                        "when": "string", "subject": "string"},
    "review": {"question": "string", "evidence_ids": "array"},
    "submit": {"label": "string", "basis": "string", "evidence": "array"},
    "return_review": {"finding": "string", "evidence": "array"},
    # S8–S10。参数的**语义**在 prompts.TOOL_ARGUMENTS 里给模型看,这里只描述
    # 原生工具模式要的类型(§04.2「两种模式必须输出同一动作枚举」)。
    "discover_evidence": {"concepts": "array", "page_size": "integer"},
    "analyze_events": {"items": "array"},
    "verify_criteria": {"claims": "array"},
}


def tool_definitions(allowed_actions):
    """native_tools 模式的 `tools` 载荷。"""
    return [{"type": "function",
             "function": {"name": name,
                          "parameters": {"type": "object",
                                         "properties": {k: {"type": v} for k, v
                                                        in TOOL_SCHEMAS[name].items()}}}}
            for name in allowed_actions if name in TOOL_SCHEMAS]


def path_for(api):
    if api not in API_KINDS:
        fail(f"接口种类非法:{api!r},只允许 {list(API_KINDS)}")
    return "/v1/chat/completions" if api == "chat" else "/v1/completions"


def template_id(api, mode):
    """模板标识。completions 下提示词的包法就是模板,必须可追溯。"""
    return f"{api}.{mode}.v1"


def render(api, system, user):
    """把两段渲染成服务可接受的请求体片段。"""
    if api == "chat":
        return {"messages": [{"role": "system", "content": system},
                             {"role": "user", "content": user}]}
    # plain 包法:两段空行分隔。换这一行就是换模板。
    return {"prompt": f"{system}\n\n{user}\n\n"}


def reply_text(body, api):
    """取最终可交付回复。**不把内部推理文本当成动作**(§04.3 第 3 步)。"""
    if not isinstance(body, dict):
        fail(f"响应不是对象:{type(body).__name__}")
    choices = body.get("choices")
    if not isinstance(choices, list) or not choices:
        fail(f"响应里没有 choices:{str(body)[:120]}")
    first = choices[0]
    if not isinstance(first, dict):
        fail(f"choices[0] 不是对象:{type(first).__name__}")
    if api == "chat":
        message = first.get("message")
        message = message if isinstance(message, dict) else {}
        # 推理字段单列 —— gpt-oss 这类会把思考过程放在 reasoning/reasoning_content,
        # 把它当动作解析会让模型的草稿变成提交。
        return message.get("content") or "", message.get("reasoning_content") \
            or message.get("reasoning")
    return first.get("text") or "", None


def parse_action(text, mode, allowed_actions, tool_calls=()):
    """回复 -> 一个动作,或可修复的协议错误。

    返回 `(action, error_code)`。**v1.1 每回合只解析一个动作**,多个动作返回
    可修复协议错误;未知动作、额外键、非对象参数、不合法枚举一律 SCHEMA,
    **不从任意自然语言猜测标签**(§06)。
    """
    if mode not in ADAPTER_MODES:
        fail(f"适配模式非法:{mode!r},只允许 {list(ADAPTER_MODES)}")
    if mode == "native_tools":
        if len(tool_calls) != 1:
            return None, "SCHEMA"          # 一回合一个动作
        call = (tool_calls[0] or {}).get("function") or {}
        name = call.get("name")
        try:
            args = json.loads(call.get("arguments") or "{}",
                              object_pairs_hook=_no_duplicate_keys)
        except (json.JSONDecodeError, ValueError):
            return None, "SCHEMA"
        if name not in ACTIONS or name not in allowed_actions \
                or not isinstance(args, dict):
            return None, "SCHEMA"
        return {"action": name, "args": args}, None

    parsed = _sole_object(text)
    if parsed is None:
        return None, "SCHEMA"
    # D 直接作答:回复就是提案本身,适配器把它封装为 submit(§05.2)。
    # Z 只给 `label` 一个字段,同样是直接作答 —— 封装形状不同,但都不是动作对象。
    # **只按形状封装,不补字段**:`{"label":"POS","reason":"…"}` 原样往下传,
    # 由校验器按 SCHEMA 拒,而不是在这里被悄悄修成合法提案(验收项 T03)。
    if set(parsed) in ({"label", "basis", "evidence"}, {"label"}):
        parsed = {"action": "submit", "args": parsed}
    if set(parsed) != {"action", "args"}:
        return None, "SCHEMA"
    action, args = parsed["action"], parsed["args"]
    if action not in ACTIONS or action not in allowed_actions:
        return None, "SCHEMA"
    if not isinstance(args, dict):
        return None, "SCHEMA"
    return {"action": action, "args": args}, None
