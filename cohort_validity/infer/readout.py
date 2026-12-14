"""端点输出的读取 —— 方案 CV2 §11。

端点是冻结的,所以这一层不做任何"改进":它只负责把服务返回的东西**如实**
变成一个分数或一个硬标签,并在读不出来的时候说读不出来。

两条底线:

* **缺失候选绝不作零概率处理。** 一个缺失的 ``log P(1)`` 补成 0 会变成概率 1,
  补成 ``-inf`` 会变成概率 0 —— 两种补法都在凭空制造一个模型没给出的判断。
  缺失就是 ``None``。
* **超限不静默截断。** 超出上下文限制的请求登记为 INVALID,不偷偷截短正文
  再当作一次正常判定。

只允许技术失败原样重试一次,**禁止按答案重试**。
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from typing import Literal

#: 硬标签的预定格式:整个回答必须是单个 ASCII 数字 0 或 1。
#: 提示词要求 "Return one ASCII digit, 1 or 0, without explanation",
#: 所以带解释的回答是**非法输出**而不是需要被宽容解析的回答 —— 放宽解析
#: 等于偷偷改了任务。
HARD_LABEL_PATTERN = re.compile(r"^[01]$")

ReadoutStatus = Literal[
    "ok",
    "missing_candidate",
    "identical_candidate_tokens",
    "context_limit_exceeded",
    "illegal_output",
    "empty_output",
    "transport_failure",
]


@dataclass(frozen=True)
class CandidateLogprobs:
    """同一回答起点上两个候选的有限对数概率。

    ``None`` 表示该候选的分数不可得 —— 服务只给 top-k 而候选不在其中、
    读出被截断、或后端根本不暴露 logprobs。
    """

    logprob_0: float | None
    logprob_1: float | None
    token_0: str | None = None
    token_1: str | None = None

    @property
    def complete(self) -> bool:
        return self.logprob_0 is not None and self.logprob_1 is not None

    @property
    def finite(self) -> bool:
        return self.complete and all(
            math.isfinite(v) for v in (self.logprob_0, self.logprob_1)  # type: ignore[arg-type]
        )

    @property
    def tokens_distinct(self) -> bool:
        """两个候选必须各是一个**不同**的 token(方案 §11 验收要求)。

        若 tokenizer 把 "0" 和 "1" 映射到同一个 token,分数之差恒为 0,
        整个分数模式就是假的。未提供 token 信息时不做判断。
        """
        if self.token_0 is None or self.token_1 is None:
            return True
        return self.token_0 != self.token_1


@dataclass(frozen=True)
class Readout:
    """一次调用读出的结果。"""

    score: float | None
    hard_label: int | None
    status: ReadoutStatus
    raw_output: str | None = None

    @property
    def score_valid(self) -> bool:
        return self.score is not None

    @property
    def usable(self) -> bool:
        """至少有一种可用的判定依据。两者皆无即计入技术失败 I。"""
        return self.score is not None or self.hard_label is not None


def score_from(candidates: CandidateLogprobs) -> tuple[float | None, ReadoutStatus]:
    """``s = log P(1 | x) − log P(0 | x)``。

    任一候选缺失或非有限即返回 ``None`` —— **不补零,不补 -inf**。
    """
    if not candidates.tokens_distinct:
        return None, "identical_candidate_tokens"
    if not candidates.complete:
        return None, "missing_candidate"
    if not candidates.finite:
        return None, "missing_candidate"
    return candidates.logprob_1 - candidates.logprob_0, "ok"  # type: ignore[operator]


def hard_label_from(raw_output: str | None) -> tuple[int | None, ReadoutStatus]:
    """按预定格式解析 0 或 1。非法输出保留原样并登记,不做宽容解析。"""
    if raw_output is None:
        return None, "transport_failure"
    text = raw_output.strip()
    if not text:
        return None, "empty_output"
    if HARD_LABEL_PATTERN.match(text):
        return int(text), "ok"
    return None, "illegal_output"


def read(
    *,
    candidates: CandidateLogprobs | None = None,
    raw_output: str | None = None,
    context_limit_exceeded: bool = False,
) -> Readout:
    """把一次调用的原始返回读成 :class:`Readout`。

    超限优先 —— 一个被截断的输入上得出的任何答案都不是对完整小结的判定。
    """
    if context_limit_exceeded:
        return Readout(None, None, "context_limit_exceeded", raw_output)

    score: float | None = None
    score_status: ReadoutStatus = "missing_candidate"
    if candidates is not None:
        score, score_status = score_from(candidates)

    hard, hard_status = hard_label_from(raw_output)

    if score is not None:
        status: ReadoutStatus = "ok"
    elif hard is not None:
        status = score_status if candidates is not None else "ok"
    else:
        status = hard_status if candidates is None else score_status

    return Readout(score=score, hard_label=hard, status=status, raw_output=raw_output)


@dataclass(frozen=True)
class EndpointFingerprint:
    """端点标识与可见的推理参数(方案 §11:服务指纹变化须隔离批次)。

    服务不可见的配置记为 ``None`` 而不是猜一个值 —— 「未知」是一条可以报告的
    信息,猜出来的值不是。
    """

    endpoint_id: str
    model_identity: str | None
    revision: str | None
    template_digest: str | None
    context_limit: int | None
    visible_parameters: tuple[tuple[str, str], ...] = ()

    def digest(self) -> str:
        import hashlib

        payload = "\x1f".join(
            [
                self.endpoint_id,
                self.model_identity or "unknown",
                self.revision or "unknown",
                self.template_digest or "unknown",
                str(self.context_limit) if self.context_limit else "unknown",
                *(f"{k}={v}" for k, v in sorted(self.visible_parameters)),
            ]
        )
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()


class EndpointChanged(RuntimeError):
    """服务指纹与本批次登记的不一致。"""


def assert_same_endpoint(
    observed: EndpointFingerprint, registered_digest: str
) -> None:
    """断言端点没变。

    方案 §11:**若服务指纹变化,隔离批次后核对,禁止直接混合结果。** 混进来的
    那部分无法事后分离 —— 它和同批次的其他行长得一模一样。
    """
    if observed.digest() != registered_digest:
        raise EndpointChanged(
            f"端点指纹 {observed.digest()[:16]}… 与本批次登记的 "
            f"{registered_digest[:16]}… 不一致。隔离该批次后核对,不要混合结果。"
        )
