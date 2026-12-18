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

from ..contract import fail
from . import adapters

#: 04 §1 的候选别名。**这些是别名,不是端点** —— 真实配置由受控环境注入。
MODEL_ALIASES = {
    "oss120": "gpt-oss-120b",
    "llama70": "meta-llama/Llama-3.3-70B-Instruct",
    "gemma31": "google/gemma-4-31B",
    "med27": "google/medgemma-27b-text-it",
}

#: 注入配置必须给齐的字段。缺一不可 —— 能力不明不能开跑(§04.1)。
ENDPOINT_FIELDS = ("alias", "served_model_id", "base_url", "api",
                   "adapter_mode", "service_revision")


class Endpoint:
    """一个已核准的端点。构造即校验,之后不可变。"""

    __slots__ = ENDPOINT_FIELDS + ("allowed_hosts", "adapter_revision")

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
        if adapter_mode not in adapters.ADAPTER_MODES:
            fail(f"适配模式非法:{adapter_mode!r}")
        for name, value in (("served_model_id", served_model_id),
                            ("service_revision", service_revision)):
            if not isinstance(value, str) or not value.strip():
                fail(f"{name} 必须由受控环境给出,收到 {value!r} —— "
                     "服务 ID 漂移会让两个运行不可比")
        self.alias, self.served_model_id = alias, served_model_id
        self.base_url, self.api = base_url.rstrip("/"), api
        self.adapter_mode, self.service_revision = adapter_mode, service_revision
        self.allowed_hosts = tuple(allowed_hosts)
        self.adapter_revision = adapter_revision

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

        with budget.reserve(1) as ticket:
            try:
                reply = self._transport(self.endpoint.url, body, self.timeout)
            except urllib.error.URLError as err:
                # 预留**不撤销** —— 无法证明未发出,超时不视作免费(§02.3)。
                receipt.update(error_code="TIMEOUT", finish_reason=None,
                               ended_at=time.time())
                self.receipts.append(receipt)
                return None, "TIMEOUT", receipt
            usage = reply.get("usage") or {}
            ticket.settle(input_tokens=usage.get("prompt_tokens"),
                          output_tokens=usage.get("completion_tokens"))

        text, reasoning = adapters.reply_text(reply, self.endpoint.api)
        finish = (reply.get("choices") or [{}])[0].get("finish_reason")
        receipt.update(served_model_id=reply.get("model"),
                       finish_reason=finish, ended_at=time.time(),
                       usage={"input_tokens": usage.get("prompt_tokens"),
                              "output_tokens": usage.get("completion_tokens"),
                              "reasoning_tokens": usage.get("reasoning_tokens"),
                              "source": "service", "complete": finish is not None},
                       had_reasoning=bool(reasoning),
                       # 只有服务明确说正常收尾才敢说没截断
                       truncated=False if finish == "stop" else
                       (True if finish == "length" else None))
        if receipt["served_model_id"] and \
                receipt["served_model_id"] != self.endpoint.served_model_id:
            fail(f"服务返回的模型 ID 是 {receipt['served_model_id']!r},"
                 f"配置是 {self.endpoint.served_model_id!r} —— 服务 ID 漂移,"
                 "阻断该配置,排查后新建运行")
        if receipt["truncated"]:
            receipt["error_code"] = "CONTEXT_LOSS"
            self.receipts.append(receipt)
            return None, "CONTEXT_LOSS", receipt

        action, error = adapters.parse_action(
            text, self.endpoint.adapter_mode, allowed_actions)
        receipt["error_code"] = error
        self.receipts.append(receipt)
        return action, error, receipt


def _post(url, payload, timeout):
    """stdlib 实现。换掉它就能在离线测试里注入假传输。"""
    import json as _json
    request = urllib.request.Request(
        url, data=_json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return _json.loads(response.read().decode("utf-8"))
