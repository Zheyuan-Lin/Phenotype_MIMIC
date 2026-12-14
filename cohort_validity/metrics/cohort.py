"""主要终点 —— 方案 §13。

    每千条平均失败 = (1000 / 8) × Σ_q (FP_q + FN_q + I_q) / N_q

三个分量必须保留:误纳 FP、漏纳 FN、技术失败 I。同一记录在同一条查询里
至多计一次错。任一 N_q 为 0,主指标不可估 —— **禁止重分权重**。
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field

from cohort_validity.queries.catalog import CATALOG, PHENOTYPES, Query

#: 参考或预测中表示「无有效值」的记号。U(读完仍无法判定)、M(源文本损坏)
#: 和技术失败都落在这里。方案 §7:**不能把 U/M 默认为 0**。
INVALID = None


@dataclass(frozen=True)
class Record:
    """一条可判定住院记录上的一组参考与预测标签。

    参考侧的 ``None`` 表示 U/M,使该记录在依赖该表型的查询上被掩码。
    预测侧的 ``None`` 表示技术失败(解析失败、静默截断、INVALID),
    记入 I 而不是当作 0。
    """

    record_id: str
    patient_id: str
    reference: Mapping[str, int | None]
    prediction: Mapping[str, int | None]

    def __post_init__(self) -> None:
        for side, labels in (("reference", self.reference), ("prediction", self.prediction)):
            missing = [p for p in PHENOTYPES if p not in labels]
            if missing:
                raise KeyError(f"{self.record_id} 的 {side} 缺少表型 {missing}")
            bad = {k: v for k, v in labels.items() if v not in (0, 1, None)}
            if bad:
                raise ValueError(f"{self.record_id} 的 {side} 含非法值 {bad}")


@dataclass
class QueryScore:
    """一条查询上的计分结果。"""

    qid: str
    n: int = 0  #: N_q,所需参考标签均有效的记录数
    fp: int = 0  #: 误纳
    fn: int = 0  #: 漏纳
    tp: int = 0
    tn: int = 0
    technical: int = 0  #: I_q,必需字段有技术失败
    masked: int = 0  #: 参考 U/M 导致被掩码,不进 N_q
    reference_positive: int = 0

    @property
    def failures(self) -> int:
        return self.fp + self.fn + self.technical

    @property
    def failure_rate(self) -> float:
        if self.n == 0:
            raise ZeroDivisionError(f"{self.qid} 的 N_q 为 0,该查询的失败率不可估")
        return self.failures / self.n

    @property
    def sensitivity(self) -> float | None:
        """队列灵敏度。无参考阳性时记 NA(方案 §13)。"""
        denom = self.tp + self.fn
        return None if denom == 0 else self.tp / denom

    @property
    def precision(self) -> float | None:
        """队列精确率。无预测阳性时未定义(方案 §13)。"""
        denom = self.tp + self.fp
        return None if denom == 0 else self.tp / denom

    @property
    def jaccard(self) -> float | None:
        """两个名单的交集占并集之比。"""
        denom = self.tp + self.fp + self.fn
        return None if denom == 0 else self.tp / denom

    @property
    def size_bias(self) -> int:
        """队列人数的有符号偏差 B = FP − FN。"""
        return self.fp - self.fn

    @property
    def membership_error(self) -> int:
        """成员错误 M = FP + FN。技术失败不计入,它另有分量。"""
        return self.fp + self.fn


def required_phenotypes(query: Query) -> tuple[str, ...]:
    """从真值向量推出一条查询实际依赖哪些表型。

    不手工维护依赖表 —— 翻转某一位若能改变任一组合的输出,该位即为必需。
    这样目录逻辑改动时依赖关系自动跟着改,不会出现代码与注释不同步。
    """
    from cohort_validity.queries.catalog import all_label_combinations

    needed = []
    for p in PHENOTYPES:
        for combo in all_label_combinations():
            flipped = dict(combo)
            flipped[p] = 1 - combo[p]
            if query(combo) != query(flipped):
                needed.append(p)
                break
    return tuple(needed)


def _fill(labels: Mapping[str, int | None]) -> dict[str, int]:
    """把 None 填成 0,仅用于非必需位。调用方须先检查必需位全部有效。"""
    return {p: (0 if labels[p] is None else labels[p]) for p in PHENOTYPES}


def score_query(records: Iterable[Record], query: Query) -> QueryScore:
    """对一条查询逐记录计分。"""
    needed = required_phenotypes(query)
    score = QueryScore(qid=query.qid)

    for rec in records:
        if any(rec.reference[p] is INVALID for p in needed):
            score.masked += 1
            continue

        score.n += 1
        # 非必需位上的 U/M 不影响这条查询的输出(required_phenotypes 已证),
        # 填 0 只是为了满足函数签名。
        ref_in = query(_fill(rec.reference))
        if ref_in:
            score.reference_positive += 1

        if any(rec.prediction[p] is INVALID for p in needed):
            score.technical += 1
            continue

        pred_in = query(_fill(rec.prediction))

        if ref_in and pred_in:
            score.tp += 1
        elif ref_in and not pred_in:
            score.fn += 1
        elif not ref_in and pred_in:
            score.fp += 1
        else:
            score.tn += 1

    return score


@dataclass
class PrimaryEndpoint:
    """主要终点及其三个分量。"""

    per_1000: float | None
    scores: dict[str, QueryScore] = field(default_factory=dict)
    estimable: bool = True
    reason: str | None = None

    @property
    def components(self) -> dict[str, int]:
        return {
            "false_inclusion": sum(s.fp for s in self.scores.values()),
            "false_exclusion": sum(s.fn for s in self.scores.values()),
            "technical": sum(s.technical for s in self.scores.values()),
        }


def primary_endpoint(
    records: Sequence[Record], queries: Sequence[Query] = CATALOG
) -> PrimaryEndpoint:
    """计算每千条平均入组判断失败数。

    对冻结目录等权。任一 N_q 为 0 则整个主指标不可估 —— 方案 §13 明令此时
    不得把权重重分给其余查询,因为那会把「这条查询无法评估」悄悄变成
    「这条查询没有错误」。
    """
    scores = {q.qid: score_query(records, q) for q in queries}

    empty = [qid for qid, s in scores.items() if s.n == 0]
    if empty:
        return PrimaryEndpoint(
            per_1000=None,
            scores=scores,
            estimable=False,
            reason=f"查询 {empty} 的 N_q 为 0,主指标不可估。禁止重分权重。",
        )

    total = sum(s.failures / s.n for s in scores.values())
    return PrimaryEndpoint(per_1000=(1000.0 / len(queries)) * total, scores=scores)


def membership_mismatch_rate(
    records: Sequence[Record], queries: Sequence[Query] = CATALOG
) -> float | None:
    """有效输出内的纯成员错配率 —— 技术失败剔除后的 (FP+FN)/N。

    方案 §13 要求在主指标之外**另给**这个数,这样读者能分清「模型判错了」
    和「请求根本没跑成」。
    """
    num = 0
    den = 0
    for q in queries:
        s = score_query(records, q)
        valid = s.n - s.technical
        if valid > 0:
            num += s.membership_error
            den += valid
    return None if den == 0 else num / den
