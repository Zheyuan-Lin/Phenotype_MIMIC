"""队列差异的来源分解 —— 方案 §14(E09a–E09d)。

这一层回答论文的机制问题:人数可以完全正确,名单却是错的。每个分析都保留
阴性结果 —— 分解出来是 0 本身就是结论。
"""

from __future__ import annotations

import random
from collections.abc import Sequence
from dataclasses import dataclass

from cohort_validity.metrics.cohort import QueryScore, Record, score_query
from cohort_validity.queries.catalog import PHENOTYPES, Query

# ---------------------------------------------------------------- E09a

@dataclass(frozen=True)
class MembershipSplit:
    """人数与名单为什么会分离。

    ``hidden`` 是只看队列规模时被掩盖的成员错误。它等于 ``2 × min(FP, FN)``
    —— 一次误纳和一次漏纳相互抵消,人数不动,两条记录的入组状态却都错了。
    """

    fp: int
    fn: int

    def __post_init__(self) -> None:
        if self.fp < 0 or self.fn < 0:
            raise ValueError(
                f"误纳与漏纳都是计数,不能为负(收到 FP={self.fp}, FN={self.fn})。"
                "出现负数说明上游掩码或分母算错了。"
            )

    @property
    def membership_error(self) -> int:
        """M = FP + FN。"""
        return self.fp + self.fn

    @property
    def size_bias(self) -> int:
        """B = FP − FN,有符号。"""
        return self.fp - self.fn

    @property
    def hidden(self) -> int:
        """M − |B| = 2·min(FP, FN)。两种算法必须给出同一个数。"""
        return self.membership_error - abs(self.size_bias)

    def check_identity(self) -> None:
        """断言恒等式。失败意味着上游计数本身坏了。"""
        if self.hidden != 2 * min(self.fp, self.fn):
            raise AssertionError(
                f"恒等式不成立: M−|B| = {self.hidden},2·min(FP,FN) = "
                f"{2 * min(self.fp, self.fn)}"
            )


def membership_split(score: QueryScore) -> MembershipSplit:
    """从一条查询的计分结果取出 E09a 的三个量。

    方案 §14:按查询报告**绝对量**;M 为 0 时不算比例。
    """
    split = MembershipSplit(fp=score.fp, fn=score.fn)
    split.check_identity()
    return split


# ---------------------------------------------------------------- E09b

@dataclass(frozen=True)
class PairDecomposition:
    """同一对表型的 AND 与 OR 的精确分解。

    恒等式:``E_AND + E_OR = e_a + e_b − 2S``

    其中 ``e`` 是各自的标签错误数,``S`` 是参考与预测在这一对上**方向相反**
    的记录数(参考 10 / 预测 01,或参考 01 / 预测 10)。S 刻画的是两个错误
    互相补偿的那部分 —— 它在 AND 和 OR 上同时消失。
    """

    phenotype_a: str
    phenotype_b: str
    e_a: int
    e_b: int
    swaps: int
    e_and: int
    e_or: int

    def check_identity(self) -> None:
        lhs = self.e_and + self.e_or
        rhs = self.e_a + self.e_b - 2 * self.swaps
        if lhs != rhs:
            raise AssertionError(
                f"[{self.phenotype_a},{self.phenotype_b}] E_AND+E_OR = {lhs} ≠ "
                f"e_a+e_b−2S = {rhs}"
            )


def decompose_pair(records: Sequence[Record], a: str, b: str) -> PairDecomposition:
    """对同一对表型、同一批完整记录做 E09b 分解。

    只在这一对的 AND 与 OR **等权且掩码相同**时才成立。主目录含排除式和嵌套
    查询,方案 §14 明令不得直接套用此式 —— 所以这里只接受裸的一对表型,
    自己构造 AND/OR,不从主目录取查询。
    """
    for p in (a, b):
        if p not in PHENOTYPES:
            raise KeyError(f"未知表型 {p!r}")
    if a == b:
        raise ValueError("E09b 需要两个不同的表型")

    complete = [
        r for r in records
        if all(r.reference[p] is not None and r.prediction[p] is not None for p in (a, b))
    ]

    e_a = sum(1 for r in complete if r.reference[a] != r.prediction[a])
    e_b = sum(1 for r in complete if r.reference[b] != r.prediction[b])
    swaps = sum(
        1 for r in complete
        if (r.reference[a], r.reference[b]) in ((1, 0), (0, 1))
        and (r.prediction[a], r.prediction[b])
        == (r.reference[b], r.reference[a])
    )
    e_and = sum(
        1 for r in complete
        if (r.reference[a] & r.reference[b]) != (r.prediction[a] & r.prediction[b])
    )
    e_or = sum(
        1 for r in complete
        if (r.reference[a] | r.reference[b]) != (r.prediction[a] | r.prediction[b])
    )

    out = PairDecomposition(a, b, e_a, e_b, swaps, e_and, e_or)
    out.check_identity()
    return out


# ---------------------------------------------------------------- E09c

@dataclass(frozen=True)
class PermutationResult:
    """分层置换的结果。"""

    qid: str
    observed: int
    permuted_median: float
    interval: tuple[float, float]
    n_permutations: int

    @property
    def difference(self) -> float:
        """实测与置换中位数的差。正值表示错误落点比随机更伤队列。"""
        return self.observed - self.permuted_median


def permute_error_placement(
    records: Sequence[Record],
    query: Query,
    *,
    n_permutations: int = 2000,
    seed: int = 20261214,
) -> PermutationResult:
    """固定人工标签,在每个表型内重新摆放错误承载记录。

    方案 §14 E09c:按参考阳性和阴性**分层**独立打乱,保持每一层的 FP 与 FN
    数量不变,重算队列错误。差异可来自共病条件下的误差,也可来自跨标签依赖
    —— 这一步只量化差异,不归因。

    刻意使用人工参考做机制诊断,**不能充当推理前的预测器**。
    """
    rng = random.Random(seed)
    observed = score_query(records, query).membership_error

    complete = [
        r for r in records
        if all(r.reference[p] is not None and r.prediction[p] is not None
               for p in PHENOTYPES)
    ]

    # 每个表型 × 参考值分层,记录该层内哪些位置是错的。
    strata: dict[tuple[str, int], list[int]] = {}
    errors: dict[tuple[str, int], int] = {}
    for p in PHENOTYPES:
        for ref_val in (0, 1):
            idx = [i for i, r in enumerate(complete) if r.reference[p] == ref_val]
            strata[(p, ref_val)] = idx
            errors[(p, ref_val)] = sum(
                1 for i in idx if complete[i].prediction[p] != complete[i].reference[p]
            )

    draws: list[int] = []
    for _ in range(n_permutations):
        shuffled: list[dict[str, int]] = [dict() for _ in complete]
        for p in PHENOTYPES:
            for ref_val in (0, 1):
                idx = strata[(p, ref_val)]
                wrong = set(rng.sample(idx, errors[(p, ref_val)])) if idx else set()
                for i in idx:
                    shuffled[i][p] = (1 - ref_val) if i in wrong else ref_val

        permuted = [
            Record(r.record_id, r.patient_id, r.reference, shuffled[i])
            for i, r in enumerate(complete)
        ]
        draws.append(score_query(permuted, query).membership_error)

    draws.sort()
    mid = len(draws) // 2
    median = draws[mid] if len(draws) % 2 else (draws[mid - 1] + draws[mid]) / 2
    lo = draws[int(0.025 * (len(draws) - 1))]
    hi = draws[int(0.975 * (len(draws) - 1))]
    return PermutationResult(query.qid, observed, median, (lo, hi), n_permutations)


# ---------------------------------------------------------------- E09d

def leave_one_phenotype_out(
    records: Sequence[Record], queries: Sequence[Query]
) -> dict[str, dict[str, object]]:
    """逐项移除使用某一表型的查询,报告剩余条数与失败总量。

    方案 §14 E09d:原差接近 0 时**不计算贡献百分比** —— 一个接近零的分母会
    把噪声放大成「某表型贡献了 300%」。
    """
    from cohort_validity.metrics.cohort import required_phenotypes

    baseline = sum(score_query(records, q).failures for q in queries)
    out: dict[str, dict[str, object]] = {}
    for p in PHENOTYPES:
        kept = [q for q in queries if p not in required_phenotypes(q)]
        remaining = sum(score_query(records, q).failures for q in kept)
        out[p] = {
            "queries_remaining": len(kept),
            "failures_baseline": baseline,
            "failures_without": remaining,
            "absolute_difference": baseline - remaining,
            "share": None if baseline < 10 else (baseline - remaining) / baseline,
            "share_suppressed_reason": (
                "基线失败数 < 10,比例不稳定,只报绝对量" if baseline < 10 else None
            ),
        }
    return out
