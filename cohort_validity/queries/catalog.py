"""研究查询目录 —— 方案 §9。

查询在看到任何新预测之前冻结。每条查询是四项表型标签上的一个布尔函数,
附一个 16 位真值向量:对四位输入的全部 16 种组合求值的结果。真值向量是
目录的指纹 —— 改动任何一条逻辑,向量就变,下游的评分表因此拒绝与旧结果
相比。

模型**不直接回答入组问题**。八条查询一律由同一张表型预测表经这里的确定性
布尔运算生成,从而把提取错误和逻辑执行错误分开(方案 §10 末)。

语料维度:MIMIC-IV 是主设计。MIMIC-III 作为 E13 迁移检查有自己的目录,
因为可用的人工标注项不同 —— 见 ``cohort_validity/queries/catalog_mimic3.py``。
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass

#: 主研究锁定的四项表型(方案 §6)。顺序即真值向量的位序。
PHENOTYPES: tuple[str, ...] = ("A", "B", "C", "D")

PHENOTYPE_NAMES: Mapping[str, str] = {
    "A": "hypertension",
    "B": "type_2_diabetes",
    "C": "depression",
    "D": "obesity",
}


@dataclass(frozen=True)
class Query:
    """一条冻结的研究查询。

    Attributes:
        qid: 目录编号,Q01–Q08。
        expr: 人类可读的逻辑式,用于报表与论文表格。
        fn: 判定函数。接受一个 {表型: 0/1} 映射,返回 0/1。
        purpose: 研究用途。方案 §9 要求两位领域研究者在**看模型输出之前**
            写出每条查询的用途。
    """

    qid: str
    expr: str
    fn: Callable[[Mapping[str, int]], int]
    purpose: str

    def __call__(self, labels: Mapping[str, int]) -> int:
        missing = [p for p in PHENOTYPES if p not in labels]
        if missing:
            raise KeyError(f"{self.qid} 需要全部四项标签,缺少 {missing}")
        bad = {k: v for k, v in labels.items() if v not in (0, 1)}
        if bad:
            raise ValueError(
                f"{self.qid} 只接受 0/1 标签,收到 {bad}。"
                "U/M 与技术失败必须在调用之前被掩码,不能当作 0。"
            )
        return int(self.fn(labels))

    def truth_vector(self) -> tuple[int, ...]:
        """对 16 种输入组合求值,返回长度 16 的真值向量。"""
        return tuple(self(combo) for combo in all_label_combinations())


def all_label_combinations() -> tuple[dict[str, int], ...]:
    """四位标签的全部 16 种组合,按 ABCD 的二进制升序。

    位序固定为 A 最高位、D 最低位,索引 i 的组合即 i 的四位二进制。
    这个顺序是真值向量的契约,改动它等于改动目录指纹。
    """
    combos = []
    for i in range(16):
        combos.append(
            {p: (i >> (len(PHENOTYPES) - 1 - j)) & 1 for j, p in enumerate(PHENOTYPES)}
        )
    return tuple(combos)


CATALOG: tuple[Query, ...] = (
    Query(
        "Q01",
        "A AND B",
        lambda x: x["A"] & x["B"],
        "高血压与 2 型糖尿病共存。最常见的心代谢共病队列,AND 的基准形态。",
    ),
    Query(
        "Q02",
        "B AND D",
        lambda x: x["B"] & x["D"],
        "2 型糖尿病且有肥胖。证据形式差异最大的一对 —— D 允许数值证据。",
    ),
    Query(
        "Q03",
        "A OR B",
        lambda x: x["A"] | x["B"],
        "高血压或 2 型糖尿病,含两者共存。与 Q01 同底,隔离运算符效应。",
    ),
    Query(
        "Q04",
        "C OR D",
        lambda x: x["C"] | x["D"],
        "宽筛抑郁或肥胖。主要用于考查 OR 规则在低共现对上的行为。",
    ),
    Query(
        "Q05",
        "B AND NOT A",
        lambda x: x["B"] & (1 - x["A"]),
        "符合 2 型糖尿病定义,未满足高血压定义。排除式,NOT 取研究定义的补集。",
    ),
    Query(
        "Q06",
        "A AND NOT B",
        lambda x: x["A"] & (1 - x["B"]),
        "符合高血压定义,未满足 2 型糖尿病定义。Q05 的反向,检验方向不对称。",
    ),
    Query(
        "Q07",
        "C AND (A OR B)",
        lambda x: x["C"] & (x["A"] | x["B"]),
        "抑郁且至少一项指定心代谢表型。嵌套查询,三项表型同时参与。",
    ),
    Query(
        "Q08",
        "(A OR B) AND NOT D",
        lambda x: (x["A"] | x["B"]) & (1 - x["D"]),
        "至少一项心代谢表型且未满足肥胖定义。嵌套 + 排除的组合形态。",
    ),
)

#: 主分析对冻结目录**等权**(方案 §9)。不按 T 的阳性人数改权。
QUERY_WEIGHTS: Mapping[str, float] = {q.qid: 1.0 for q in CATALOG}

BY_ID: Mapping[str, Query] = {q.qid: q for q in CATALOG}


def catalog_fingerprint() -> str:
    """目录的 SHA-256 指纹:编号 + 真值向量,与注释和用途文字无关。

    冻结后写进 ``templates/queries.csv`` 与锁 2。评分脚本核对指纹不符即拒绝
    与旧结果相比 —— 逻辑改了,旧数就不是同一个任务上的数。
    """
    import hashlib

    payload = "\x1f".join(
        f"{q.qid}={''.join(str(b) for b in q.truth_vector())}" for q in CATALOG
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def enrol(labels: Mapping[str, int]) -> dict[str, int]:
    """对一条记录执行全部八条查询,返回 {查询编号: 0/1}。"""
    return {q.qid: q(labels) for q in CATALOG}
