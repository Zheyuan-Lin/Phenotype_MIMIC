"""EvoPheno v1.0 —— 规范见 docs/EvoPheno_Implementation_v1.md。

第一步交付独立评分器。调用顺序不可换,`evaluate()` 是唯一公开入口:

    清单(受控区的启用任务 + 封存参考) → 核对键 → 算分母与指标 → 配对比较

分母来自清单,不是收到的行数;参考来自封存参考表,不是预测自带的字段。
"""

from .contract import CLASSES, DataError, FINAL_STATES, PHENOTYPES, classify, fail
from .manifest import build, from_rows, predictions_from_rows
from .paired import check_margins, paired, transition
from .reconcile import unify
from .report import write_reports
from .score import (check_identities, completeness, macro_f1, score, summarise,
                    unestimable)

__all__ = ["CLASSES", "DataError", "FINAL_STATES", "PHENOTYPES", "classify",
           "fail", "build", "from_rows", "predictions_from_rows",
           "check_margins", "paired", "transition", "unify", "write_reports",
           "check_identities", "completeness", "macro_f1", "score", "summarise",
           "unestimable", "evaluate"]


def evaluate(baseline, candidate, manifest):
    """核对 → 评分 → 配对 → 完整性。任何键的问题必须在算分之前拒绝。"""
    rows = unify(baseline, candidate, manifest)
    scores = score(rows, manifest["scope"])
    result = paired(rows, scores)
    check_margins(rows, scores, result)
    return {**scores, **result,
            "completeness": {run: completeness(rows, manifest, run)
                             for run in ("baseline", "candidate")}}
