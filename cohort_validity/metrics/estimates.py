"""下游研究估计偏差 —— 方案 §15(E10)。

所有 estimand 均为**样本内、出院小结定义下的描述量**。不解释为真实人群患病率,
不把共病关联解释为因果关系(方案 §15 末)。
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

from cohort_validity.metrics.cohort import Record
from cohort_validity.queries.catalog import PHENOTYPES

Side = Literal["reference", "prediction"]


def _labels(rec: Record, side: Side) -> dict[str, int | None]:
    return dict(rec.reference if side == "reference" else rec.prediction)


# ---------------------------------------------------------------- E10a

@dataclass(frozen=True)
class Proportion:
    """一项表型的阳性比例。"""

    phenotype: str
    positives: int
    decidable: int

    @property
    def value(self) -> float | None:
        return None if self.decidable == 0 else self.positives / self.decidable


def proportion(records: Sequence[Record], phenotype: str, side: Side) -> Proportion:
    """阳性记录数除以可判定记录数。"""
    vals = [_labels(r, side)[phenotype] for r in records]
    valid = [v for v in vals if v is not None]
    return Proportion(phenotype, sum(valid), len(valid))


def proportion_difference(
    records: Sequence[Record], phenotype: str
) -> dict[str, float | None]:
    """预测减参考的百分点差。参考接近零时不报相对差(方案 §15)。"""
    ref = proportion(records, phenotype, "reference")
    pred = proportion(records, phenotype, "prediction")
    if ref.value is None or pred.value is None:
        return {"absolute_pp": None, "relative": None, "reason": "分母为 0,不估"}
    abs_pp = (pred.value - ref.value) * 100
    return {
        "reference": ref.value,
        "prediction": pred.value,
        "absolute_pp": abs_pp,
        "relative": None if ref.value < 0.01 else (pred.value - ref.value) / ref.value,
        "reason": "参考比例 < 1%,不报相对差" if ref.value < 0.01 else None,
    }


# ---------------------------------------------------------------- E10b

@dataclass(frozen=True)
class Comorbidity:
    """P(A=1 | B=1) —— 在满足 B 的记录中满足 A 的比例。"""

    outcome: str
    condition: str
    numerator: int
    denominator: int

    @property
    def value(self) -> float | None:
        return None if self.denominator == 0 else self.numerator / self.denominator

    @property
    def sparse(self) -> bool:
        """分母低于 30 单列探索(方案 §15)。"""
        return 0 < self.denominator < 30


def comorbidity(
    records: Sequence[Record], outcome: str, condition: str, side: Side
) -> Comorbidity:
    num = den = 0
    for r in records:
        lab = _labels(r, side)
        if lab[condition] is None or lab[outcome] is None:
            continue
        if lab[condition] == 1:
            den += 1
            num += lab[outcome]
    return Comorbidity(outcome, condition, num, den)


# ---------------------------------------------------------------- E10c

@dataclass(frozen=True)
class OddsRatio:
    """未经调整的 log odds ratio 及其原始四格。"""

    a: int  #: 两者均阳
    b: int  #: 行阳列阴
    c: int  #: 行阴列阳
    d: int  #: 两者均阴

    @property
    def sparse(self) -> bool:
        """任一四格少于 5 即标为稀疏(方案 §15)。"""
        return min(self.a, self.b, self.c, self.d) < 5

    @property
    def has_zero_cell(self) -> bool:
        return 0 in (self.a, self.b, self.c, self.d)

    def log_or(self) -> float | None:
        """零格时**不报**常规有限 log OR —— 返回 None,由调用方决定是否加 0.5。"""
        if self.has_zero_cell:
            return None
        return math.log((self.a * self.d) / (self.b * self.c))

    def log_or_haldane(self) -> float:
        """统一加 0.5 的敏感性结果。只能作为敏感性,不能顶替主估计。"""
        return math.log(((self.a + 0.5) * (self.d + 0.5)) / ((self.b + 0.5) * (self.c + 0.5)))


def odds_ratio(records: Sequence[Record], row: str, col: str, side: Side) -> OddsRatio:
    cells = {(1, 1): 0, (1, 0): 0, (0, 1): 0, (0, 0): 0}
    for r in records:
        lab = _labels(r, side)
        if lab[row] is None or lab[col] is None:
            continue
        cells[(lab[row], lab[col])] += 1
    return OddsRatio(cells[(1, 1)], cells[(1, 0)], cells[(0, 1)], cells[(0, 0)])


# ---------------------------------------------------------------- 四格替换

@dataclass(frozen=True)
class SubstitutionDiagnostic:
    """逐步替换分子与筛选条件 —— 方案 §15 最有解释力的对照。

    以 ``condition`` 定义入组、``outcome`` 作为被估计的表型:

    ===== ============ ============
    记号   入组条件      被统计表型
    ===== ============ ============
    r00    人工          人工
    r10    **模型**      人工
    r01    人工          **模型**
    r11    模型          模型
    ===== ============ ============

    入组贡献 = [(r10−r00) + (r11−r01)] / 2
    测量贡献 = [(r01−r00) + (r11−r10)] / 2

    两项相加**精确等于**总偏差 r11−r00。它们可以相互抵消 —— 这正是需要分开
    报告的理由:总偏差为零不代表两个环节都没错。
    """

    outcome: str
    condition: str
    r00: float
    r10: float
    r01: float
    r11: float
    denominators: dict[str, int]

    @property
    def total_bias(self) -> float:
        return self.r11 - self.r00

    @property
    def enrolment_contribution(self) -> float:
        return ((self.r10 - self.r00) + (self.r11 - self.r01)) / 2

    @property
    def measurement_contribution(self) -> float:
        return ((self.r01 - self.r00) + (self.r11 - self.r10)) / 2

    @property
    def interaction(self) -> float:
        """交互差 r11 − r10 − r01 + r00。"""
        return self.r11 - self.r10 - self.r01 + self.r00

    def check_identity(self, tol: float = 1e-12) -> None:
        total = self.enrolment_contribution + self.measurement_contribution
        if abs(total - self.total_bias) > tol:
            raise AssertionError(
                f"两项贡献之和 {total!r} 与总偏差 {self.total_bias!r} 不等"
            )


def substitution_diagnostic(
    records: Sequence[Record], outcome: str, condition: str
) -> SubstitutionDiagnostic | None:
    """在同一批**四项输入全部完整**的记录上计算四个比例。

    方案 §15:四个比例必须在同一批记录上算,否则分解不成立。任一比例分母为 0
    则不估。
    """
    for p in (outcome, condition):
        if p not in PHENOTYPES:
            raise KeyError(f"未知表型 {p!r}")

    complete = [
        r for r in records
        if all(r.reference[p] is not None and r.prediction[p] is not None
               for p in PHENOTYPES)
    ]

    def ratio(cond_side: Side, out_side: Side) -> tuple[float | None, int]:
        num = den = 0
        for r in complete:
            if _labels(r, cond_side)[condition] == 1:
                den += 1
                num += _labels(r, out_side)[outcome]
        return (None if den == 0 else num / den), den

    r00, d00 = ratio("reference", "reference")
    r10, d10 = ratio("prediction", "reference")
    r01, d01 = ratio("reference", "prediction")
    r11, d11 = ratio("prediction", "prediction")

    if None in (r00, r10, r01, r11):
        return None

    out = SubstitutionDiagnostic(
        outcome=outcome,
        condition=condition,
        r00=r00,  # type: ignore[arg-type]
        r10=r10,  # type: ignore[arg-type]
        r01=r01,  # type: ignore[arg-type]
        r11=r11,  # type: ignore[arg-type]
        denominators={"r00": d00, "r10": d10, "r01": d01, "r11": d11},
    )
    out.check_identity()
    return out
