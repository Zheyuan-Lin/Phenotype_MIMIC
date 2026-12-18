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
           "record_evidence", "review", "submit", "return_review")

_JSON_OBJECT = re.compile(r"\{.*\}", re.DOTALL)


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
    choices = body.get("choices") or []
    if not choices:
        fail(f"响应里没有 choices:{str(body)[:120]}")
    first = choices[0]
    if api == "chat":
        message = first.get("message") or {}
        # 推理字段单列 —— gpt-oss 这类会把思考过程放在 reasoning/reasoning_content,
        # 把它当动作解析会让模型的草稿变成提交。
        return message.get("content") or "", message.get("reasoning_content") \
            or message.get("reasoning")
    return first.get("text") or "", None


def parse_action(text, mode, allowed_actions):
    """回复 -> 一个动作,或可修复的协议错误。

    返回 `(action, error_code)`。**v1.1 每回合只解析一个动作**,多个动作返回
    可修复协议错误;未知动作、额外键、非对象参数、不合法枚举一律 SCHEMA,
    **不从任意自然语言猜测标签**(§06)。
    """
    if mode not in ADAPTER_MODES:
        fail(f"适配模式非法:{mode!r},只允许 {list(ADAPTER_MODES)}")
    found = _JSON_OBJECT.findall(text or "")
    if not found:
        return None, "SCHEMA"
    if len(found) > 1:
        return None, "SCHEMA"          # 一回合一个动作
    try:
        parsed = json.loads(found[0])
    except json.JSONDecodeError:
        return None, "SCHEMA"
    if not isinstance(parsed, dict):
        return None, "SCHEMA"
    # D 直接作答:回复就是提案本身,适配器把它封装为 submit(§05.2)。
    if set(parsed) == {"label", "basis", "evidence"}:
        parsed = {"action": "submit", "args": parsed}
    if set(parsed) != {"action", "args"}:
        return None, "SCHEMA"
    action, args = parsed["action"], parsed["args"]
    if action not in ACTIONS or action not in allowed_actions:
        return None, "SCHEMA"
    if not isinstance(args, dict):
        return None, "SCHEMA"
    return {"action": action, "args": args}, None
