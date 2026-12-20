"""模型客户端 —— 检查路由、实际模型、上下文与完成原因(docs 03、05)。

一次 `send` 对应恰好一次真实请求:**不重试、不修复、不回退**。端点身份由受控
环境注入,不写进代码。只走白名单主机,正文是受限数据,发错地方收不回来。
"""

import asyncio
import dataclasses
import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request

from .core import ConfigBlocked, DataError, fail

#: 候选别名 → 服务名的默认值。真实 served_model_id 由环境注入。
MODEL_ALIASES = {
    "oss120": "gpt-oss-120b",
    "llama70": "meta-llama/Llama-3.3-70B-Instruct",
    "gemma31": "google/gemma-4-31B",
    "med27": "google/medgemma-27b-text-it",
}

API_PATHS = {"chat": "/v1/chat/completions", "completions": "/v1/completions"}

COMPLETE_FINISH = ("stop", "end_turn")
TRUNCATED_FINISH = ("length", "max_tokens")


class ContextExceeded(DataError):
    """渲染后的输入加输出预留超过上下文。该任务记 FAIL(CONTEXT),请求不发出。"""


@dataclasses.dataclass(frozen=True)
class Endpoint:
    alias: str
    model: str
    base_url: str
    api: str
    allowed_hosts: tuple
    #: 上下文上限(token)。未知就不能证明全文可达,真实运行拒绝。
    context_tokens: int = None

    def __post_init__(self):
        if self.api not in API_PATHS:
            fail(f"接口种类非法:{self.api!r}")
        host = urllib.parse.urlparse(self.base_url).hostname
        if not self.allowed_hosts or host not in self.allowed_hosts:
            raise ConfigBlocked(f"主机 {host!r} 不在白名单 {list(self.allowed_hosts)} 内")
        if any(self.base_url.rstrip("/").endswith(p) for p in API_PATHS.values()):
            fail("base_url 只给到服务名为止,接口路径由 api 决定")

    @property
    def url(self):
        return self.base_url.rstrip("/") + API_PATHS[self.api]

    def fingerprint(self):
        return {"alias": self.alias, "model": self.model, "api": self.api,
                "context_tokens": self.context_tokens,
                "template": f"{self.api}.v3"}


def endpoint_from_env(alias):
    """`EVO_<ALIAS>_{MODEL,ROUTE,API,CONTEXT}` 与 `EVO_ALLOWED_HOSTS`。"""
    prefix = f"EVO_{alias.upper()}_"
    model = os.environ.get(prefix + "MODEL", "").strip()
    route = os.environ.get(prefix + "ROUTE", "").strip()
    if not model or not route:
        raise ConfigBlocked(f"缺 {prefix}MODEL 或 {prefix}ROUTE —— 端点身份由受控环境注入")
    context = os.environ.get(prefix + "CONTEXT", "").strip()
    if context and not context.isdigit():
        raise ConfigBlocked(f"{prefix}CONTEXT 必须是整数,收到 {context!r}")
    hosts = tuple(h for h in os.environ.get("EVO_ALLOWED_HOSTS", "").split(",") if h)
    return Endpoint(alias=alias, model=model, base_url=route,
                    api=os.environ.get(prefix + "API", "chat").strip() or "chat",
                    allowed_hosts=hosts,
                    context_tokens=int(context) if context else None)


def render(api, messages):
    """消息 → 请求体片段。completions 下的拼法本身就是模板,记作 `completions.v3`。"""
    if api == "chat":
        return {"messages": messages}
    turns = [f"{m['role'].upper()}:\n{m['content']}" for m in messages]
    return {"prompt": "\n\n".join(turns) + "\n\nASSISTANT:\n"}


@dataclasses.dataclass
class Reply:
    text: str = ""
    finish: str = None
    model: str = None
    input_tokens: int = None
    output_tokens: int = None
    #: None 表示正常;否则 TIMEOUT / TRUNCATED / FINISH / MALFORMED。
    error: str = None
    latency_ms: int = 0
    prompt_tokens_counted: int = None


def _int_or_none(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return int(value) if float(value).is_integer() else None


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """重定向会把正文带到未核准的地址,一律不跟(I4)。"""

    def redirect_request(self, *args, **kwargs):
        return None


_OPENER = urllib.request.build_opener(_NoRedirect)


def _post(url, body, timeout):
    request = urllib.request.Request(
        url, data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json"}, method="POST")
    with _OPENER.open(request, timeout=timeout) as response:
        return json.loads(response.read().decode("utf-8"))


class Client:
    """一个端点一个客户端。信号量限制在途请求数,含复核与嵌套调用(R1)。

    Args:
        transport: `async (url, body, timeout) -> dict`。测试与干跑注入假端点。
        count_tokens: `async (endpoint, body) -> int`,按端点实际模板计数。
            缺省走 llama.cpp 的 `/apply-template` + `/tokenize`。
    """

    def __init__(self, endpoint, *, concurrency=8, timeout=300,
                 transport=None, count_tokens=None):
        if endpoint.context_tokens is None:
            raise ConfigBlocked(f"{endpoint.alias} 的上下文上限未知,不能证明全文可达(I1)")
        self.endpoint = endpoint
        self.timeout = timeout
        self._sem = asyncio.Semaphore(concurrency)
        self._transport = transport or (lambda u, b, t: asyncio.to_thread(_post, u, b, t))
        self._count = count_tokens or llamacpp_token_count
        self.in_flight = 0
        self.peak_in_flight = 0

    async def send(self, messages, *, max_tokens, decoding=None):
        endpoint = self.endpoint
        body = {"model": endpoint.model, **render(endpoint.api, messages),
                **(decoding or {}), "max_tokens": max_tokens}
        counted = await self._count(endpoint, body)
        if counted + max_tokens > endpoint.context_tokens:
            raise ContextExceeded(
                f"输入 {counted} + 输出预留 {max_tokens} > 上下文 {endpoint.context_tokens}")
        if urllib.parse.urlparse(endpoint.url).hostname not in endpoint.allowed_hosts:
            raise ConfigBlocked("目的地不在白名单内")

        async with self._sem:
            self.in_flight += 1
            self.peak_in_flight = max(self.peak_in_flight, self.in_flight)
            started = time.monotonic()
            try:
                raw = await self._transport(endpoint.url, body, self.timeout)
            except urllib.error.HTTPError as err:
                if 300 <= err.code < 400:
                    raise ConfigBlocked(f"服务返回重定向 {err.code},不跟随") from err
                if 400 <= err.code < 500 and err.code not in (408, 429):
                    raise ConfigBlocked(f"服务返回 {err.code}:未授权、路径或服务名不符") from err
                raw = None
            except (urllib.error.URLError, TimeoutError, OSError, asyncio.TimeoutError):
                raw = None
            finally:
                self.in_flight -= 1
            latency = int((time.monotonic() - started) * 1000)

        if raw is None:
            return Reply(error="TIMEOUT", latency_ms=latency, prompt_tokens_counted=counted)
        return self._read(raw, latency, counted)

    def _read(self, raw, latency, counted):
        try:
            choice = raw["choices"][0]
            text = (choice["message"].get("content") if self.endpoint.api == "chat"
                    else choice.get("text")) or ""
            finish = choice.get("finish_reason")
        except (KeyError, IndexError, TypeError, AttributeError):
            return Reply(error="MALFORMED", latency_ms=latency, prompt_tokens_counted=counted)
        served = raw.get("model")
        if served != self.endpoint.model:
            raise ConfigBlocked(f"服务返回模型 {served!r},配置是 {self.endpoint.model!r}")
        usage = raw.get("usage") if isinstance(raw.get("usage"), dict) else {}
        reply = Reply(text=text, finish=finish, model=served,
                      input_tokens=_int_or_none(usage.get("prompt_tokens")),
                      output_tokens=_int_or_none(usage.get("completion_tokens")),
                      latency_ms=latency, prompt_tokens_counted=counted)
        if finish in TRUNCATED_FINISH:
            reply.error = "TRUNCATED"
        elif finish not in COMPLETE_FINISH:
            reply.error = "FINISH"
        return reply


async def llamacpp_token_count(endpoint, body):
    """llama.cpp:`/apply-template` 渲染服务端实际聊天模板,`/tokenize` 计数。

    2026-12-19 在 BMI 三个端点上实测,与回执 `usage.prompt_tokens` 逐一相等。
    """
    root = endpoint.base_url.rstrip("/")
    try:
        if "messages" in body:
            rendered = await asyncio.to_thread(
                _post, root + "/apply-template", {"messages": body["messages"]}, 60)
            prompt = rendered["prompt"]
        else:
            prompt = body["prompt"]
        out = await asyncio.to_thread(
            _post, root + "/tokenize", {"content": prompt, "add_special": True}, 60)
    except (urllib.error.URLError, OSError, KeyError) as err:
        raise ConfigBlocked(f"无法按端点 tokenizer 计数:{err}") from err
    tokens = out.get("tokens")
    if not isinstance(tokens, list):
        raise ConfigBlocked(f"/tokenize 没有返回 tokens:{str(out)[:120]}")
    return len(tokens)
