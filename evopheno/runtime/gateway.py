"""统一模型网关 —— 规范 v1.1 §01.1、§04。

**注册表只有别名,不含 URL、不含密钥、不含病历**(§04.1)。实际 served_model_id、
base URL、路由、凭据和批准用途由受控环境注入。本机解析不了内网名是正常的 ——
端点配置本来就不该写死在代码里。

**只走获准的主机。** 白名单来自注入的配置。正文是 MIMIC-IV 受限数据,一个写错
的 base_url 就是一次对外披露,而且发出去收不回来。白名单之外**直接拒绝**,
不尝试、不回退、不记日志后继续。

**网关不碰金标、不挑病例、不改定义、不判参考对错**(§04 职责)。发给模型的消息
不含患者键、运行组、参考或数据集分区。
"""

import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

from ..contract import DataError, fail
from . import adapters


class ConfigurationBlocked(DataError):
    """配置层面的失败 —— 授权、服务 ID 漂移、模板不兼容。

    §04.4:这类**阻断该配置**,排查后新建运行,**不是一次任务失败**。
    所以它不该被循环接住变成一行 FAIL。
    """


class ServiceUnavailable(RuntimeError):
    """服务暂时不可达。**任务局部失败**,由循环写成一行 FAIL(TIMEOUT)。"""

#: 04 §1 的候选别名。**这些是别名,不是端点** —— 真实配置由受控环境注入。
MODEL_ALIASES = {
    "oss120": "gpt-oss-120b",
    "llama70": "meta-llama/Llama-3.3-70B-Instruct",
    "gemma31": "google/gemma-4-31B",
    "med27": "google/medgemma-27b-text-it",
}

#: 表示「正常收尾、输入完整」的 finish_reason。
#:
#: 原先只认 `stop`,于是 native_tools 模式下的 `tool_calls` 被当成「截断状态未知」,
#: confirm_sent 空转,同一条逐字引文在 JSON 模式通过、在原生工具模式得到
#: OUT_OF_VIEW(审查 2026-12-19)。正常完成的终止原因不止一种。
COMPLETE_FINISH = ("stop", "tool_calls", "function_call", "end_turn")

#: 明确表示输出被截断的 finish_reason。其余一律按**未知**处理,不得计为已验证。
TRUNCATED_FINISH = ("length", "max_tokens", "content_filter")

#: 注入配置必须给齐的字段。缺一不可 —— 能力不明不能开跑(§04.1)。
ENDPOINT_FIELDS = ("alias", "served_model_id", "base_url", "api",
                   "adapter_mode", "service_revision")


class Endpoint:
    """一个已核准的端点。构造即校验,**之后真的不可变**。

    原先 `base_url` 可以直接赋值换掉(审查 2026-12-18)—— 已核准的配置被改成
    另一个目的地,而白名单只在构造时查过一次。现在属性只读,且发送前**再验一次
    最终目的地**:冻结配置和校验落点是两件事,都要做。
    """

    __slots__ = tuple(f"_{f}" for f in ENDPOINT_FIELDS) + \
        ("_allowed_hosts", "_adapter_revision")

    def __init__(self, *, alias, served_model_id, base_url, api, adapter_mode,
                 service_revision, allowed_hosts, adapter_revision="v1.1"):
        if alias not in MODEL_ALIASES:
            fail(f"未知别名 {alias!r},可选 {sorted(MODEL_ALIASES)}")
        if not allowed_hosts:
            fail("必须显式给出主机白名单 —— 空白名单等于不设限")
        host = urllib.parse.urlparse(base_url).hostname
        if host not in tuple(allowed_hosts):
            fail(f"主机 {host!r} 不在白名单 {list(allowed_hosts)} 内 —— "
                 "正文是受限数据,发错地方收不回来。不尝试、不回退。")
        adapters.path_for(api)
        # **基址不能自带接口路径。** 服务文档里 medgemma 那一行给的就是带
        # `/v1/completions` 的完整地址,整条粘进来会拼成
        # `/v1/completions/v1/completions` —— 服务回 404,而 404 会被当成配置
        # 阻断,排查时看到的却是"路径或服务名不符"(2026-12-19 复查端点文档)。
        trimmed = base_url.rstrip("/")
        for kind in adapters.API_KINDS:
            if trimmed.endswith(adapters.path_for(kind)):
                fail(f"base_url 已经带了接口路径 {adapters.path_for(kind)!r} —— "
                     "只给到服务名为止,接口路径由 api 决定")
        if adapter_mode not in adapters.ADAPTER_MODES:
            fail(f"适配模式非法:{adapter_mode!r}")
        # 原生工具调用挂在 chat 的 message.tool_calls 上,completions 接口根本
        # 没有这个字段 —— 这个组合下每个良构回复都会解析成 SCHEMA,整轮把预算
        # 烧成一堆记在模型头上的 FAIL(code review 2026-12-19)。构造时就拦。
        if api == "completions" and adapter_mode == "native_tools":
            fail("completions 接口没有原生工具调用通道 —— 这个组合下每个任务都会"
                 "失败成 SCHEMA。改用 json_action,或换 chat 接口。")
        for name, value in (("served_model_id", served_model_id),
                            ("service_revision", service_revision)):
            if not isinstance(value, str) or not value.strip():
                fail(f"{name} 必须由受控环境给出,收到 {value!r} —— "
                     "服务 ID 漂移会让两个运行不可比")
        object.__setattr__(self, "_alias", alias)
        object.__setattr__(self, "_served_model_id", served_model_id)
        object.__setattr__(self, "_base_url", base_url.rstrip("/"))
        object.__setattr__(self, "_api", api)
        object.__setattr__(self, "_adapter_mode", adapter_mode)
        object.__setattr__(self, "_service_revision", service_revision)
        object.__setattr__(self, "_allowed_hosts", tuple(allowed_hosts))
        object.__setattr__(self, "_adapter_revision", adapter_revision)

    def __setattr__(self, name, value):
        fail(f"端点已冻结,不能改 {name} —— 已核准的配置被改成另一个目的地,"
             "白名单却只在构造时查过一次")

    alias = property(lambda self: self._alias)
    served_model_id = property(lambda self: self._served_model_id)
    base_url = property(lambda self: self._base_url)
    api = property(lambda self: self._api)
    adapter_mode = property(lambda self: self._adapter_mode)
    service_revision = property(lambda self: self._service_revision)
    allowed_hosts = property(lambda self: self._allowed_hosts)
    adapter_revision = property(lambda self: self._adapter_revision)

    def check_destination(self, url):
        """发送前核对最终落点。冻结之外**再查一次** —— 两道都要。"""
        host = urllib.parse.urlparse(url).hostname
        if host not in self._allowed_hosts:
            fail(f"目的地 {host!r} 不在白名单 {list(self._allowed_hosts)} 内")
        return url

    @property
    def url(self):
        return self.base_url + adapters.path_for(self.api)

    def fingerprint(self):
        """写进 `run_manifest.json` 的模型指纹(§07.3)。"""
        return {"alias": self.alias, "served_model_id": self.served_model_id,
                "api": self.api, "adapter_mode": self.adapter_mode,
                "adapter_revision": self.adapter_revision,
                "service_revision": self.service_revision,
                "template_id": adapters.template_id(self.api, self.adapter_mode)}


class Generation:
    """采样配置。**分别记 requested / applied / unsupported** —— 能力不明不能
    声称确定性(§04.2)。"""

    def __init__(self, *, temperature=0.0, top_p=1.0, max_output_tokens=1024,
                 seed=None, supports=()):
        self.requested = {"temperature": temperature, "top_p": top_p,
                          "max_output_tokens": max_output_tokens, "seed": seed}
        supported = set(supports)
        self.unsupported = sorted(k for k, v in self.requested.items()
                                  if v is not None and k not in supported)
        self.applied = {k: v for k, v in self.requested.items()
                        if k in supported and v is not None}

    def payload(self):
        names = {"temperature": "temperature", "top_p": "top_p",
                 "max_output_tokens": "max_tokens", "seed": "seed"}
        return {names[k]: v for k, v in self.applied.items()}

    def record(self):
        return {"requested": dict(self.requested), "applied": dict(self.applied),
                "unsupported": list(self.unsupported),
                "deterministic": "seed" in self.applied
                and self.applied.get("temperature") == 0.0}


class Gateway:
    """一个运行一个网关。端点、采样、超时在构造时锁定。"""

    def __init__(self, endpoint, generation, *, run_id, timeout=120,
                 transport=None):
        self.endpoint = endpoint
        self.generation = generation
        self.run_id = run_id
        self.timeout = timeout
        self._transport = transport or _post
        self.receipts = []

    def fingerprint(self):
        return {**self.endpoint.fingerprint(), "generation":
                self.generation.record(), "timeout": self.timeout}

    def send(self, *, task_key, system, user, allowed_actions, budget,
             branch_id="main", step_id=1, retry=False, input_spans=()):
        """发一次请求,返回 `(action, error_code, receipt)`。

        §04.3:发送前在共享预算里**原子预留**;`step_id` 保留、每次实际发送用新的
        `request_id`;仅凭 HTTP 成功不能宣称输入未截断,所以 `truncated` 只在服务
        明确给出 `finish_reason` 时才敢断言。
        """
        request_id = uuid.uuid4().hex[:12]
        receipt = {"run_id": self.run_id, "task_key": list(task_key),
                   "branch_id": branch_id, "step_id": step_id,
                   "request_id": request_id, "retry": bool(retry),
                   "model_alias": self.endpoint.alias,
                   "adapter_revision": self.endpoint.adapter_revision,
                   "template_id": adapters.template_id(self.endpoint.api,
                                                       self.endpoint.adapter_mode),
                   "input_spans": [list(s) for s in input_spans],
                   "started_at": time.time()}
        body = {**adapters.render(self.endpoint.api, system, user),
                "model": self.endpoint.served_model_id,
                **self.generation.payload()}
        if self.endpoint.adapter_mode == "native_tools":
            body["tools"] = adapters.tool_definitions(allowed_actions)

        url = self.endpoint.check_destination(self.endpoint.url)
        # token 也要预留 —— 原先只预留请求数,1 token 的上限下实际用量会把余额
        # 冲成负数(审查 2026-12-18)。估不准就按输出上限留,结算时退回多的。
        estimate = _estimate_input_tokens(body)
        reserve_out = self.generation.applied.get("max_output_tokens", 0)
        with budget.reserve(1, input_tokens=estimate,
                            output_tokens=reserve_out) as ticket:
            try:
                reply = self._transport(url, body, self.timeout)
            except urllib.error.HTTPError as err:
                # 4xx 基本都是**配置问题**:401/403 未授权、404 路径或服务名不对、
                # 400 多半是提示超长。它们对整轮的每个任务都会复现,记成逐任务的
                # 技术失败等于把一个配置错误摊成几千行 FAIL(code review 2026-12-19)。
                ticket.settle()          # 请求确实发出去了,先记进 used
                if 400 <= err.code < 500 and err.code not in (408, 429):
                    raise ConfigurationBlocked(
                        f"服务返回 {err.code} —— 配置层面的失败(未授权、路径或"
                        "服务名不符、请求不合法)。阻断该配置,排查后新建运行,"
                        "不得当成一次模型错误") from err
                # 5xx 与 408/429 是暂时不可用,按冻结策略退避重试(§04.4)
                receipt.update(error_code="TIMEOUT", http_status=err.code,
                               finish_reason=None, ended_at=time.time())
                self.receipts.append(receipt)
                return None, "TIMEOUT", receipt
            except (urllib.error.URLError, TimeoutError, OSError) as err:
                # 预留**不撤销** —— 无法证明未发出,超时不视作免费(§02.3)。
                # 把请求数结算成"确实发了一次",token 保持未知预留。
                ticket.settle()
                receipt.update(error_code="TIMEOUT", finish_reason=None,
                               ended_at=time.time(), transport_error=type(err).__name__)
                self.receipts.append(receipt)
                return None, "TIMEOUT", receipt
            usage = _usage_of(reply)
            ticket.settle(input_tokens=usage.get("prompt_tokens"),
                          output_tokens=usage.get("completion_tokens"))

        # **外层回包先校验再取值**。`choices: [null]` 曾让 AttributeError 穿出
        # Gateway.send,任务停在 RUNNING 且没有审计行(审查 2026-12-19)。
        # 服务回了什么形状不是我们能约束的,所以解析失败按**任务局部失败**处理。
        try:
            text, reasoning = adapters.reply_text(reply, self.endpoint.api)
            finish = _finish_of(reply)
        except (AttributeError, TypeError, KeyError, IndexError, DataError) as err:
            receipt.update(error_code="CONTEXT_LOSS", finish_reason=None,
                           ended_at=time.time(),
                           malformed_reply=type(err).__name__)
            self.receipts.append(receipt)
            return None, "CONTEXT_LOSS", receipt
        receipt.update(served_model_id=reply.get("model"),
                       finish_reason=finish, ended_at=time.time(),
                       usage={"input_tokens": usage.get("prompt_tokens"),
                              "output_tokens": usage.get("completion_tokens"),
                              "reasoning_tokens": usage.get("reasoning_tokens"),
                              "source": "service" if usage else "missing",
                              # 服务没给用量就是不完整 —— 原先只看 finish_reason,
                              # 于是空 usage 也被标成 complete(审查 2026-12-18)
                              "complete": bool(usage)
                              and usage.get("prompt_tokens") is not None
                              and usage.get("completion_tokens") is not None},
                       had_reasoning=bool(reasoning),
                       # 只有服务明确说正常收尾才敢说没截断
                       truncated=False if finish in COMPLETE_FINISH else
                       (True if finish in TRUNCATED_FINISH else None))
        if receipt["served_model_id"] and \
                receipt["served_model_id"] != self.endpoint.served_model_id:
            raise ConfigurationBlocked(
                 f"服务返回的模型 ID 是 {receipt['served_model_id']!r},"
                 f"配置是 {self.endpoint.served_model_id!r} —— 服务 ID 漂移,"
                 "阻断该配置,排查后新建运行")
        if receipt["truncated"]:
            receipt["error_code"] = "CONTEXT_LOSS"
            self.receipts.append(receipt)
            return None, "CONTEXT_LOSS", receipt

        action, error = adapters.parse_action(
            text, self.endpoint.adapter_mode, allowed_actions,
            tool_calls=_tool_calls(reply, self.endpoint.api))
        receipt["error_code"] = error
        self.receipts.append(receipt)
        return action, error, receipt


def _choice_of(reply):
    """第一个 choice,形状不对就报错而不是在下游抛 AttributeError。"""
    if not isinstance(reply, dict):
        fail(f"响应不是对象:{type(reply).__name__}")
    choices = reply.get("choices")
    if not isinstance(choices, list) or not choices:
        fail(f"响应里没有 choices:{str(reply)[:120]}")
    first = choices[0]
    if not isinstance(first, dict):
        fail(f"choices[0] 不是对象:{type(first).__name__}")
    return first


def _finish_of(reply):
    return _choice_of(reply).get("finish_reason")


def _usage_of(reply):
    usage = reply.get("usage") if isinstance(reply, dict) else None
    return usage if isinstance(usage, dict) else {}


def _estimate_input_tokens(body):
    """发送前的输入估计。按字符数保守折算 —— 真实值由服务回执校正。

    §04.3 第 1 步要求「计算真实聊天模板和工具定义占用」。这里给的是上界估计,
    不是精确计数;结算时按服务报的 prompt_tokens 退回多预留的部分。
    """
    import json as _json
    text = _json.dumps(body, ensure_ascii=False)
    return max(1, len(text) // 3)


def _tool_calls(reply, api):
    """原生工具调用。chat 接口把它放在 message.tool_calls。"""
    if api != "chat":
        return ()
    message = ((reply.get("choices") or [{}])[0].get("message") or {})
    return tuple(message.get("tool_calls") or ())


def _post(url, payload, timeout):
    """stdlib 实现。换掉它就能在离线测试里注入假传输。"""
    import json as _json
    request = urllib.request.Request(
        url, data=_json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return _json.loads(response.read().decode("utf-8"))
