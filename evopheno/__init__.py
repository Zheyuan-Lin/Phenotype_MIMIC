"""EvoPheno v1.0 —— 规范见 docs/EvoPheno_Implementation_v1.md。

第一步交付独立评分器。调用顺序不可换,`evaluate()` 是唯一公开入口:

    清单(受控区的启用任务 + 封存参考) → 核对键 → 算分母与指标 → 配对比较

分母来自清单,不是收到的行数;参考来自封存参考表,不是预测自带的字段。
"""

from .contract import CLASSES, DataError, FINAL_STATES, PHENOTYPES, classify, fail
from .definitions import Library, make_card
from .deferred import paired_bootstrap, verify_resources
from .manifest import build, from_rows, predictions_from_rows
from .paired import by_phenotype as paired_by_phenotype
from .paired import check_margins, paired, transition
from .reconcile import unify
from .runtime import Scheduler, disabled_tasks, expected_tasks
from .report import write_reports
from .text import context, coverage, digest, search, units
from .validate import submit, validate
from .workspace import Budget, Workspace
from .score import (check_identities, completeness, macro_f1, patient_support,
                    score, summarise, unestimable)

__all__ = ["CLASSES", "DataError", "FINAL_STATES", "PHENOTYPES", "classify",
           "fail", "build", "from_rows", "predictions_from_rows",
           "paired_bootstrap", "verify_resources", "Library", "make_card",
           "Scheduler", "expected_tasks", "disabled_tasks",
           "Budget", "Workspace", "units", "search", "context", "coverage",
           "digest", "validate", "submit",
           "check_margins", "paired", "transition", "unify", "write_reports",
           "paired_by_phenotype", "check_identities", "completeness", "macro_f1",
           "patient_support", "score", "summarise", "unestimable", "evaluate"]


def evaluate(baseline, candidate, manifest):
    """核对 → 评分 → 配对 → 完整性。任何键的问题必须在算分之前拒绝。"""
    rows = unify(baseline, candidate, manifest)
    scores = score(rows, manifest["scope"])
    result = paired(rows, scores)
    check_margins(rows, scores, result)
    return {**scores, **result,
            "paired_by_phenotype": paired_by_phenotype(rows, manifest["scope"]),
            "completeness": {run: completeness(rows, manifest, run)
                             for run in ("baseline", "candidate")}}
