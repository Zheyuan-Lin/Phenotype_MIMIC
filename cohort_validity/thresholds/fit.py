"""判定策略与确定性阈值算法 —— 方案 CV2 §11、§12。

端点是冻结的,它能给出什么决定了可用的策略:

* **分数模式** —— 在相同回答起点取得 0 与 1 的有限对数概率,
  ``s = log P(1 | x) − log P(0 | x)``,``s >= threshold`` 判阳。
  策略 **T0**(固定 0)、**T1**(四项合并拟合一个阈值)、
  **T2**(每项独立拟合)。方案 §11 指定 M1 的 **T2** 为主分析策略。
* **硬标签模式** —— 只有二值输出或读出不完整时,按预定格式解析 0 或 1,
  策略 **H**。需要连续分数的主对照停用,其余队列分析照常。

**缺失候选绝不作零概率处理**(§11)。分数缺失按预先登记的硬标签回退并报告
数量;硬标签也缺失则记 INVALID,计入技术失败。

关键纪律:**每折仅用训练侧拟合,禁止按留出侧分数生成网格**(§12)。阈值优化
不等于概率校准;若不测概率可靠性,不作校准主张。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Literal

from cohort_validity.queries.catalog import PHENOTYPES

#: 判定策略。登记顺序即并列时的优先序(方案 §8「按登记顺序」)。
Strategy = Literal["H", "T0", "T1", "T2"]
STRATEGY_ORDER: tuple[Strategy, ...] = ("H", "T0", "T1", "T2")

#: 需要连续分数的策略。端点只给二值时这些一律停用。
SCORE_STRATEGIES = frozenset({"T0", "T1", "T2"})

#: T2 的每类最小样本数。任一类少于它就退回 T1(方案 §12)。
MIN_CLASS_FOR_T2 = 20
#: 拟合所需的最少不同分数个数。不足即退回 0。
MIN_DISTINCT_SCORES = 3


@dataclass(frozen=True)
class Observation:
    """训练区的一条判定。

    ``score`` 为 None 表示分数读出失败。方案 §12「缺失不补零」—— 这类观测被
    排除在拟合之外并计数,不能当作 s=0 参与。

    ``hard_label`` 是同一次调用解析出的二值答案,在分数缺失时作为**预先登记的
    回退**(§11)。两者都缺则这条判定是 INVALID。
    """

    phenotype: str
    score: float | None
    reference: int | None
    hard_label: int | None = None


@dataclass
class FittedThreshold:
    """一个拟合结果,连同它为什么是这个值。"""

    strategy: str
    threshold: float
    loss: int | None = None
    n_used: int = 0
    n_positive: int = 0
    n_negative: int = 0
    n_distinct_scores: int = 0
    n_dropped_invalid_score: int = 0
    n_dropped_invalid_reference: int = 0
    fallback_reason: str | None = None

    @property
    def is_fallback(self) -> bool:
        return self.fallback_reason is not None


def _usable(obs: Sequence[Observation]) -> tuple[list[tuple[float, int]], int, int]:
    """筛出可用于拟合的 (分数, 参考) 对,并统计两类丢弃原因。"""
    pairs: list[tuple[float, int]] = []
    dropped_score = dropped_ref = 0
    for o in obs:
        if o.reference is None:
            dropped_ref += 1
            continue
        if o.score is None:
            dropped_score += 1
            continue
        pairs.append((float(o.score), int(o.reference)))
    return pairs, dropped_score, dropped_ref


def candidate_thresholds(scores: Sequence[float]) -> list[float]:
    """生成候选阈值。

    按分数排序,取相邻**不同**值的中点,外加 0,再加两端 —— 一个让全部判阳的
    下界和一个让全部判阴的上界。候选集只由训练区分数决定。
    """
    distinct = sorted(set(scores))
    if not distinct:
        return [0.0]
    cands = {0.0, distinct[0] - 1.0, distinct[-1] + 1.0}
    for lo, hi in zip(distinct, distinct[1:], strict=False):
        cands.add((lo + hi) / 2.0)
    return sorted(cands)


def _best(pairs: Sequence[tuple[float, int]], cands: Sequence[float]) -> tuple[float, int]:
    """最小化 FP + FN。

    并列时先选距 0 最近的,仍并列再选较高的边界 —— 这条次序是预先登记的,
    不是实现细节:它决定了同损失下倾向保守(更高阈值 = 更少判阳)。
    """
    best_t = 0.0
    best_loss: int | None = None
    for t in cands:
        fp = sum(1 for s, y in pairs if s >= t and y == 0)
        fn = sum(1 for s, y in pairs if s < t and y == 1)
        loss = fp + fn
        if best_loss is None or (loss, abs(t), -t) < (best_loss, abs(best_t), -best_t):
            best_loss, best_t = loss, t
    return best_t, int(best_loss or 0)


def fit_t1(observations: Sequence[Observation]) -> FittedThreshold:
    """四项合并,拟合一个阈值。"""
    pairs, dropped_score, dropped_ref = _usable(observations)
    scores = [s for s, _ in pairs]
    pos = sum(1 for _, y in pairs if y == 1)
    neg = len(pairs) - pos
    distinct = len(set(scores))

    out = FittedThreshold(
        strategy="T1",
        threshold=0.0,
        n_used=len(pairs),
        n_positive=pos,
        n_negative=neg,
        n_distinct_scores=distinct,
        n_dropped_invalid_score=dropped_score,
        n_dropped_invalid_reference=dropped_ref,
    )

    if pos == 0 or neg == 0:
        out.fallback_reason = f"训练区只有一类(阳 {pos} / 阴 {neg}),退回 0"
        return out
    if distinct < MIN_DISTINCT_SCORES:
        out.fallback_reason = f"不同分数仅 {distinct} 个(< {MIN_DISTINCT_SCORES}),退回 0"
        return out

    out.threshold, out.loss = _best(pairs, candidate_thresholds(scores))
    return out


def fit_t2(
    observations: Sequence[Observation],
) -> tuple[dict[str, FittedThreshold], FittedThreshold]:
    """逐表型独立拟合。

    回退阶梯(方案 §12):不同分数 < 3 或只有一类 → 退回 0;其余若任一类少于
    20 → 退回 **T1**(而不是 0),因为此时整体分布仍可信,只是这一项太稀疏。

    Returns:
        (每项表型的拟合结果, 作为回退基准的 T1 拟合结果)
    """
    t1 = fit_t1(observations)
    per: dict[str, FittedThreshold] = {}

    for p in PHENOTYPES:
        obs_p = [o for o in observations if o.phenotype == p]
        pairs, dropped_score, dropped_ref = _usable(obs_p)
        scores = [s for s, _ in pairs]
        pos = sum(1 for _, y in pairs if y == 1)
        neg = len(pairs) - pos
        distinct = len(set(scores))

        out = FittedThreshold(
            strategy="T2",
            threshold=0.0,
            n_used=len(pairs),
            n_positive=pos,
            n_negative=neg,
            n_distinct_scores=distinct,
            n_dropped_invalid_score=dropped_score,
            n_dropped_invalid_reference=dropped_ref,
        )

        if distinct < MIN_DISTINCT_SCORES or pos == 0 or neg == 0:
            out.fallback_reason = (
                f"{p}: 不同分数 {distinct} 个、阳 {pos} / 阴 {neg},退回 0"
            )
        elif min(pos, neg) < MIN_CLASS_FOR_T2:
            out.threshold = t1.threshold
            out.fallback_reason = (
                f"{p}: 少数类仅 {min(pos, neg)} 例(< {MIN_CLASS_FOR_T2}),退回 T1 "
                f"({t1.threshold:+.4f})"
            )
        else:
            out.threshold, out.loss = _best(pairs, candidate_thresholds(scores))

        per[p] = out

    return per, t1


def apply(score: float | None, threshold: float) -> int | None:
    """把一个分数判成 0/1。读出失败返回 None,记入技术失败,**不补零**。"""
    return None if score is None else int(score >= threshold)


@dataclass(frozen=True)
class Resolution:
    """一次判定的最终标签,连同它是怎么来的。"""

    label: int | None
    source: Literal["score", "hard_fallback", "invalid", "hard"]

    @property
    def is_invalid(self) -> bool:
        return self.label is None


def resolve(
    observation: Observation, *, strategy: Strategy, threshold: float = 0.0
) -> Resolution:
    """按策略与读出情况得出最终标签 —— 方案 §11 的回退阶梯。

    ===============  ==============================================
    情况              结果
    ===============  ==============================================
    策略 H            直接用硬标签;缺失则 INVALID
    有分数            按阈值判定,``source='score'``
    无分数、有硬标签   回退到硬标签,``source='hard_fallback'``,**必须报告数量**
    两者都无          INVALID,计入技术失败 I
    ===============  ==============================================

    这个阶梯是预先登记的,不是运行时的权宜。**禁止按答案重试**(§11)。
    """
    if strategy == "H":
        if observation.hard_label is None:
            return Resolution(None, "invalid")
        return Resolution(int(observation.hard_label), "hard")

    if observation.score is not None:
        return Resolution(int(observation.score >= threshold), "score")

    if observation.hard_label is not None:
        return Resolution(int(observation.hard_label), "hard_fallback")

    return Resolution(None, "invalid")


def available_strategies(*, has_scores: bool) -> tuple[Strategy, ...]:
    """端点能力决定可用策略(方案 §11)。

    **选择分支只依据可用字段和技术有效性,不能依据哪套结果更好。**
    """
    if has_scores:
        return STRATEGY_ORDER
    return tuple(s for s in STRATEGY_ORDER if s not in SCORE_STRATEGIES)


@dataclass
class ThresholdReport:
    """写入 ``templates/thresholds.csv`` 的一行所需的全部内容。"""

    model: str
    strategy: str
    thresholds: Mapping[str, float]
    diagnostics: Mapping[str, FittedThreshold] = field(default_factory=dict)

    def rows(self) -> list[dict[str, object]]:
        out = []
        for p, t in self.thresholds.items():
            d = self.diagnostics.get(p)
            out.append(
                {
                    "model": self.model,
                    "strategy": self.strategy,
                    "phenotype": p,
                    "threshold": t,
                    "loss": None if d is None else d.loss,
                    "n_used": None if d is None else d.n_used,
                    "n_positive": None if d is None else d.n_positive,
                    "n_negative": None if d is None else d.n_negative,
                    "n_distinct_scores": None if d is None else d.n_distinct_scores,
                    "n_dropped_invalid_score": None if d is None else d.n_dropped_invalid_score,
                    "fallback_reason": None if d is None else d.fallback_reason,
                }
            )
        return out
