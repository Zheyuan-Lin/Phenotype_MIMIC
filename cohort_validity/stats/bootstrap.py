"""患者级重抽样 —— 方案 §18。

对 T 按**患者**有放回抽 5,000 次,种子 271828。每次重抽带走该患者的完整标签、
全部查询及所有方法;逐查询重算分母后求宏平均。方法差在同一重抽样内相减 ——
这保证区间反映的是配对差异,而不是两个独立估计的噪声叠加。

绝不把查询或标签行当成独立患者。八个判断是相关的,500 人不等于 4,000 个独立
样本(方案 §8)。
"""

from __future__ import annotations

import random
from collections import defaultdict
from collections.abc import Callable, Sequence
from dataclasses import dataclass

from cohort_validity.metrics.cohort import Record, primary_endpoint
from cohort_validity.queries.catalog import CATALOG, Query

SEED = 271828
N_DRAWS = 5000
#: NA 比例超过它就不给普通区间(方案 §18 第 2 条)。
NA_SHARE_LIMIT = 0.05


@dataclass(frozen=True)
class Interval:
    """一个重抽样区间,连同它的可用性判断。"""

    point: float | None
    lower: float | None
    upper: float | None
    n_draws: int
    n_na: int
    reason: str | None = None

    @property
    def na_share(self) -> float:
        return 0.0 if self.n_draws == 0 else self.n_na / self.n_draws

    @property
    def usable(self) -> bool:
        return self.lower is not None and self.upper is not None

    @property
    def is_degenerate_zero(self) -> bool:
        """区间塌成 [0, 0]。

        方案 §18:**零错误不把 [0,0] 当确定性**。观察到零次失败只说明在这个
        样本量下没看到,不说明失败率为零。
        """
        return self.lower == 0 and self.upper == 0


def by_patient(records: Sequence[Record]) -> dict[str, list[Record]]:
    """把记录按患者聚起来。重抽样的单位是患者,不是记录。"""
    groups: dict[str, list[Record]] = defaultdict(list)
    for r in records:
        groups[r.patient_id].append(r)
    return dict(groups)


def resample(
    records: Sequence[Record],
    statistic: Callable[[Sequence[Record]], float | None],
    *,
    n_draws: int = N_DRAWS,
    seed: int = SEED,
) -> Interval:
    """对任意「记录序列 → 标量」的统计量做患者级重抽样。

    ``statistic`` 返回 None 表示该次重抽样下不可估(通常是某条查询的分母为 0)。
    这些抽样记 NA 并单独计数,不被静默丢弃。
    """
    groups = by_patient(records)
    patients = sorted(groups)
    if not patients:
        return Interval(None, None, None, 0, 0, "没有患者,不可估")

    point = statistic(records)
    rng = random.Random(seed)
    draws: list[float] = []
    n_na = 0

    for _ in range(n_draws):
        picked = [rng.choice(patients) for _ in patients]
        sample: list[Record] = []
        for i, p in enumerate(picked):
            # 同一患者被抽中多次时,每一次都是独立的一份 —— 重新编号避免
            # 下游按 record_id 去重把它们合并掉。
            for r in groups[p]:
                sample.append(
                    Record(f"{r.record_id}#{i}", f"{p}#{i}", r.reference, r.prediction)
                )
        value = statistic(sample)
        if value is None:
            n_na += 1
        else:
            draws.append(value)

    if not draws:
        return Interval(point, None, None, n_draws, n_na, "全部重抽样均不可估")

    na_share = n_na / n_draws
    if na_share > NA_SHARE_LIMIT:
        return Interval(
            point, None, None, n_draws, n_na,
            f"NA 比例 {na_share:.1%} 超过 {NA_SHARE_LIMIT:.0%},不给普通区间;"
            "稀有事件请报原始计数与单查询二项区间",
        )

    draws.sort()
    lo = draws[int(0.025 * (len(draws) - 1))]
    hi = draws[int(0.975 * (len(draws) - 1))]
    return Interval(point, lo, hi, n_draws, n_na)


def primary_endpoint_interval(
    records: Sequence[Record],
    queries: Sequence[Query] = CATALOG,
    *,
    n_draws: int = N_DRAWS,
    seed: int = SEED,
) -> Interval:
    """主要终点的患者级 95% 区间。"""

    def stat(sample: Sequence[Record]) -> float | None:
        return primary_endpoint(sample, queries).per_1000

    return resample(records, stat, n_draws=n_draws, seed=seed)


def paired_difference_interval(
    records_a: Sequence[Record],
    records_b: Sequence[Record],
    queries: Sequence[Query] = CATALOG,
    *,
    n_draws: int = N_DRAWS,
    seed: int = SEED,
) -> Interval:
    """两种方法主要终点之差的区间 —— **在同一重抽样内相减**(方案 §18)。

    两组记录必须是同一批患者的同一批记录,只是预测侧不同。
    """
    index_a = {r.record_id: r for r in records_a}
    index_b = {r.record_id: r for r in records_b}
    if set(index_a) != set(index_b):
        raise ValueError(
            "配对比较要求两种方法覆盖完全相同的记录。"
            "分母不同的两个估计不能相减 —— 先统一掩码。"
        )

    def stat(sample: Sequence[Record]) -> float | None:
        # sample 带着 #i 后缀,用原始 record_id 回查另一方法的预测。
        a = list(sample)
        b = [
            Record(r.record_id, r.patient_id, r.reference,
                   index_b[r.record_id.rsplit("#", 1)[0]].prediction)
            for r in sample
        ]
        pa = primary_endpoint(a, queries).per_1000
        pb = primary_endpoint(b, queries).per_1000
        return None if pa is None or pb is None else pa - pb

    return resample(records_a, stat, n_draws=n_draws, seed=seed)
