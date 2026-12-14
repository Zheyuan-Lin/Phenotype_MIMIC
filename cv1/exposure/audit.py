"""E00 历史暴露审计 —— 方案 §1。

方案要求保管人从历史材料里提取排除键,因为不知道哪些患者已暴露就抽不出未暴露
的 T;同时明令「旧代码、缓存、预测、阈值、调参日志和人工错误笔记禁止被新流水线
导入」。

这两条要同时成立,靠的是**只让标识列通过**。本模块:

* 按**模式**发现候选来源,不接受任何人手工抄来的文件清单 —— 抄清单意味着抄的人
  先读了一遍旧项目,而那正是要避免的事;
* 每个 CSV 只取标识列(``subject_id`` / ``hadm_id`` / ``note_id`` / ``row_id``
  及其大小写变体),其余列**连读都不读进输出**;
* 输出断言只含标识列与暴露类型 —— 出现任何疑似分数、标签或预测的列即抛异常;
* 只向调用者打印**计数**,不打印任何键。

因此旧项目的分数、预测、阈值和结论不会经由这个模块进入任何人的视野,而排除键
会。方案 §1:直接删除全部痕迹会使独立性无法核查。
"""

from __future__ import annotations

import csv
import re
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path

#: 允许通过的标识列。只有这些列的值会进入输出。
IDENTIFIER_COLUMNS = frozenset(
    {
        "subject_id", "patient_id", "hadm_id", "note_id", "row_id",
        "SUBJECT_ID", "PATIENT_ID", "HADM_ID", "NOTE_ID", "ROW_ID",
    }
)

#: 患者级标识。暴露以**整位患者**为单位(方案 §1:整位患者留在开发侧)。
PATIENT_COLUMNS = frozenset({"subject_id", "patient_id", "SUBJECT_ID", "PATIENT_ID"})

#: 绝不允许出现在输出里的列名特征。命中即说明过滤层破了。
FORBIDDEN_PATTERNS = (
    re.compile(r"score|logprob|prob|p_yes|logit", re.I),
    re.compile(r"gold|label|answer|truth|y_true|prediction|predicted", re.I),
    re.compile(r"threshold|loss|f1|auroc|accuracy|precision|recall", re.I),
    re.compile(r"text|note_text|summary|evidence|span", re.I),
)

#: 路径 → 暴露类型的判定规则。方案 §1 的四类。
#: 顺序即优先级:先匹配到的胜出。
PATH_RULES: tuple[tuple[re.Pattern[str], str, str], ...] = (
    (re.compile(r"(^|/)results?/"), "compute", "曾被评估过的判定"),
    (re.compile(r"predictions?\.csv$"), "compute", "逐条预测输出"),
    (re.compile(r"(^|/)reports?/"), "human", "已被人读过的汇总"),
    (re.compile(r"pilot|sample"), "human", "工程试跑或试标样本"),
    (re.compile(r"golden|gold_"), "human", "人工裁决标签"),
    (re.compile(r"test_subject|_subject_ids"), "human", "测试集患者清单"),
    (re.compile(r"split|fold"), "human", "历史分区"),
    (re.compile(r"(^|/)reference/"), "compute", "判定网格"),
)

#: 只在这些扩展名里找键。
CANDIDATE_SUFFIXES = (".csv",)


class FilterBreach(RuntimeError):
    """过滤层被突破 —— 输出里出现了不该出现的列。"""


@dataclass(frozen=True)
class Contact:
    """一次历史接触。"""

    group_key: str
    exposure_type: str
    source: str
    basis: str

    def as_row(self) -> dict[str, str]:
        return {
            "group_key": self.group_key,
            "exposure_type": self.exposure_type,
            "source": self.source,
            "basis": self.basis,
        }


def classify(relative_path: str) -> tuple[str, str]:
    """按路径判定暴露类型。无法判定时保守归为 ``unknown``。

    方案 §1:无法还原时扩大到对应来源批次;**不能把无法核对写成没有重叠**。
    所以默认值是 ``unknown`` 而不是「无暴露」。
    """
    for pattern, kind, why in PATH_RULES:
        if pattern.search(relative_path):
            return kind, why
    return "unknown", "路径无法判定暴露类型,保守处理"


def _identifier_columns(header: list[str]) -> dict[str, int]:
    return {c: i for i, c in enumerate(header) if c in IDENTIFIER_COLUMNS}


def harvest(path: Path, root: Path) -> list[Contact]:
    """从一个文件里取出患者级标识。只读标识列。"""
    rel = str(path.relative_to(root))
    kind, why = classify(rel)

    try:
        with path.open("r", encoding="utf-8", errors="replace", newline="") as fh:
            reader = csv.reader(fh)
            header = next(reader, None)
            if not header:
                return []
            cols = _identifier_columns(header)
            patient_cols = {c: i for c, i in cols.items() if c in PATIENT_COLUMNS}
            if not patient_cols:
                return []

            seen: set[str] = set()
            for row in reader:
                for col, idx in patient_cols.items():
                    if idx < len(row):
                        value = row[idx].strip()
                        if value:
                            seen.add(f"{col.lower()}={value}")
    except OSError:
        return []

    return [Contact(k, kind, rel, why) for k in sorted(seen)]


def discover(root: Path) -> list[Path]:
    """按模式发现候选来源。不接受手工清单。"""
    return sorted(
        p
        for p in root.rglob("*")
        if p.is_file()
        and p.suffix in CANDIDATE_SUFFIXES
        and ".venv" not in p.parts
        and "__pycache__" not in p.parts
    )


def assert_output_clean(fieldnames: list[str]) -> None:
    """断言输出列里没有分数、标签、预测或文本。"""
    for name in fieldnames:
        for pattern in FORBIDDEN_PATTERNS:
            if pattern.search(name):
                raise FilterBreach(
                    f"输出列 {name!r} 命中禁止模式 {pattern.pattern!r}。"
                    "旧项目的分数、标签、预测和正文不得进入暴露清单。"
                )


def audit(
    historical_roots: list[Path], out_dir: Path
) -> dict[str, object]:
    """跑完 E00,写出 ``exposure.csv`` 与 ``eligibility.csv``。

    Returns:
        只含**计数**的摘要。调用者拿不到任何键。
    """
    contacts: list[Contact] = []
    scanned = 0
    for root in historical_roots:
        root = root.expanduser().resolve()
        if not root.is_dir():
            continue
        for path in discover(root):
            scanned += 1
            contacts.extend(harvest(path, root))

    out_dir.mkdir(parents=True, exist_ok=True)

    exposure_fields = ["group_key", "exposure_type", "source", "basis"]
    assert_output_clean(exposure_fields)
    with (out_dir / "exposure.csv").open("w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=exposure_fields)
        w.writeheader()
        for c in sorted(contacts, key=lambda c: (c.group_key, c.source)):
            w.writerow(c.as_row())

    # 一位患者可能有多种暴露类型。方案 §1:看过答案、输出或被用来选方法的,
    # 整位患者留在开发侧 —— 所以只要出现过 human 或 compute 就是 exposed。
    by_key: dict[str, set[str]] = defaultdict(set)
    for c in contacts:
        by_key[c.group_key].add(c.exposure_type)

    eligibility_fields = ["group_key", "status", "exposure_types"]
    assert_output_clean(eligibility_fields)
    counts = {"exposed": 0, "unknown": 0}
    with (out_dir / "eligibility.csv").open("w", newline="", encoding="utf-8") as fh:
        w = csv.DictWriter(fh, fieldnames=eligibility_fields)
        w.writeheader()
        for key in sorted(by_key):
            kinds = by_key[key]
            status = "exposed" if (kinds - {"unknown"}) else "unknown"
            counts[status] += 1
            w.writerow(
                {
                    "group_key": key,
                    "status": status,
                    "exposure_types": "|".join(sorted(kinds)),
                }
            )

    return {
        "files_scanned": scanned,
        "contacts": len(contacts),
        "patients_exposed": counts["exposed"],
        "patients_unknown": counts["unknown"],
        "note": (
            "eligible_for_T 不在这里产生 —— 它是新抽样框减去 exposed 与 unknown "
            "之后的余集,须在抽样框建立后计算。"
        ),
    }
