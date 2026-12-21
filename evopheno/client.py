"""llama.cpp chat endpoint client.

One `send` is exactly one real request: no retry, no repair, no fallback. Endpoint
identity comes from the environment; only allowlisted hosts are contacted.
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

ALIASES = ("oss120", "llama70", "gemma31", "med27")
CHAT_PATH = "/v1/chat/completions"

COMPLETE_FINISH = ("stop", "end_turn")
TRUNCATED_FINISH = ("length", "max_tokens")


class ContextExceeded(DataError):
    """Rendered input plus the output reserve exceeds the context; nothing is sent."""


class CountFailed(DataError):
    """The token count could not be obtained (server error, timeout, bad reply); nothing is sent."""


@dataclasses.dataclass(frozen=True)
class Endpoint:
    alias: str
    model: str
    base_url: str
    allowed_hosts: tuple
    context_tokens: int = None

    def __post_init__(self):
        host = urllib.parse.urlparse(self.base_url).hostname
        if not self.allowed_hosts or host not in self.allowed_hosts:
            raise ConfigBlocked(f"host {host!r} is not in the allowlist {list(self.allowed_hosts)}")
        if self.base_url.rstrip("/").endswith(CHAT_PATH):
            fail("base_url stops at the service route; the API path is added here")

    @property
    def url(self):
        return self.base_url.rstrip("/") + CHAT_PATH

    def fingerprint(self):
        return {"alias": self.alias, "model": self.model,
                "context_tokens": self.context_tokens}


def endpoint_from_env(alias):
    """Read `EVO_<ALIAS>_{MODEL,ROUTE,CONTEXT}` and `EVO_ALLOWED_HOSTS`."""
    prefix = f"EVO_{alias.upper()}_"
    model = os.environ.get(prefix + "MODEL", "").strip()
    route = os.environ.get(prefix + "ROUTE", "").strip()
    if not model or not route:
        raise ConfigBlocked(f"{prefix}MODEL or {prefix}ROUTE is not set")
    context = os.environ.get(prefix + "CONTEXT", "").strip()
    if context and not context.isdigit():
        raise ConfigBlocked(f"{prefix}CONTEXT must be an integer, got {context!r}")
    hosts = tuple(h for h in os.environ.get("EVO_ALLOWED_HOSTS", "").split(",") if h)
    return Endpoint(alias=alias, model=model, base_url=route, allowed_hosts=hosts,
                    context_tokens=int(context) if context else None)


@dataclasses.dataclass
class Reply:
    text: str = ""
    finish: str = None
    model: str = None
    input_tokens: int = None
    output_tokens: int = None
    # None when fine; else TIMEOUT / SERVER_ERROR / TRUNCATED / FINISH / MALFORMED
    error: str = None
    latency_ms: int = 0
    prompt_tokens_counted: int = None


def _int_or_none(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return int(value) if float(value).is_integer() else None


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Never follow a redirect: it would carry the note to an unapproved address."""

    def redirect_request(self, *args, **kwargs):
        return None


# An empty ProxyHandler disables http_proxy / https_proxy: a proxy would carry the note
# to a host the allowlist never checked.
_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect)


def _post(url, body, timeout):
    request = urllib.request.Request(
        url, data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json"}, method="POST")
    with _OPENER.open(request, timeout=timeout) as response:
        return json.loads(response.read().decode("utf-8"))


class Client:
    """One client per endpoint; a semaphore caps in-flight requests.

    `transport(url, body, timeout)` and `count_tokens(endpoint, body)` are injectable
    for tests; the defaults talk to llama.cpp.
    """

    def __init__(self, endpoint, *, concurrency=8, timeout=300,
                 transport=None, count_tokens=None):
        if endpoint.context_tokens is None:
            raise ConfigBlocked(f"{endpoint.alias}: context size unknown")
        self.endpoint = endpoint
        self.timeout = timeout
        self._sem = asyncio.Semaphore(concurrency)
        self._transport = transport or (lambda u, b, t: asyncio.to_thread(_post, u, b, t))
        self._count = count_tokens or llamacpp_token_count
        self.in_flight = 0
        self.peak_in_flight = 0

    async def prepare(self, messages, *, max_tokens, decoding=None):
        """Build the body and count it; raises ContextExceeded or CountFailed before any send."""
        endpoint = self.endpoint
        body = {"model": endpoint.model, "messages": messages,
                **(decoding or {}), "max_tokens": max_tokens}
        counted = await self._count(endpoint, body)
        if counted + max_tokens > endpoint.context_tokens:
            raise ContextExceeded(f"input {counted} + output reserve {max_tokens} > "
                                  f"context {endpoint.context_tokens}")
        return body, counted

    async def send(self, messages, *, max_tokens, decoding=None):
        body, counted = await self.prepare(messages, max_tokens=max_tokens, decoding=decoding)
        return await self.post(body, counted)

    async def post(self, body, counted):
        """Send a prepared body exactly once."""
        endpoint = self.endpoint
        error = None
        async with self._sem:
            self.in_flight += 1
            self.peak_in_flight = max(self.peak_in_flight, self.in_flight)
            started = time.monotonic()
            try:
                raw = await self._transport(endpoint.url, body, self.timeout)
            except urllib.error.HTTPError as err:
                if 300 <= err.code < 400:
                    raise ConfigBlocked(f"service returned redirect {err.code}") from err
                if err.code in (401, 403, 404):
                    raise ConfigBlocked(f"service returned {err.code}: route or model "
                                        "name is wrong") from err
                # 400 rejects this request only; 5xx includes the ~100 s gateway cut-off
                raw, error = None, ("BAD_REQUEST" if err.code == 400 else
                                    "SERVER_ERROR" if err.code >= 500 else "TIMEOUT")
            except (urllib.error.URLError, TimeoutError, OSError, asyncio.TimeoutError):
                raw, error = None, "TIMEOUT"
            except ValueError:                      # a 200 whose body is not JSON
                raw, error = None, "MALFORMED"
            finally:
                self.in_flight -= 1
            latency = int((time.monotonic() - started) * 1000)

        if raw is None:
            return Reply(error=error, latency_ms=latency, prompt_tokens_counted=counted)
        return self._read(raw, latency, counted)

    def _read(self, raw, latency, counted):
        try:
            choice = raw["choices"][0]
            text = choice["message"].get("content") or ""
            finish = choice.get("finish_reason")
        except (KeyError, IndexError, TypeError, AttributeError):
            return Reply(error="MALFORMED", latency_ms=latency, prompt_tokens_counted=counted)
        served = raw.get("model")
        if served != self.endpoint.model:
            raise ConfigBlocked(f"service answered as {served!r}, configured "
                                f"{self.endpoint.model!r}")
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
    """Render the server's own chat template with /apply-template, then count with /tokenize."""
    root = endpoint.base_url.rstrip("/")
    try:
        rendered = await asyncio.to_thread(
            _post, root + "/apply-template", {"messages": body["messages"]}, 60)
        out = await asyncio.to_thread(
            _post, root + "/tokenize", {"content": rendered["prompt"], "add_special": True}, 60)
        tokens = out["tokens"]
    except urllib.error.HTTPError as err:
        if err.code in (401, 403, 404):
            raise ConfigBlocked(f"token count endpoint returned {err.code}") from err
        raise CountFailed(f"token count failed: HTTP {err.code}") from err
    except (urllib.error.URLError, OSError, ValueError, KeyError, TypeError) as err:
        raise CountFailed(f"token count failed: {type(err).__name__}") from err
    if not isinstance(tokens, list):
        raise CountFailed("/tokenize returned no token list")
    return len(tokens)
