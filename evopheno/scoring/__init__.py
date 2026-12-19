"""独立评分器 —— 规范 §3。

**先锁分母,再看结果。** 分母来自 manifest(受控区的启用任务清单 + 封存参考),
不是收到的行数;参考由评分器从封存表关联,预测不携带 gold 也不携带患者身份。

    manifest.build → reconcile.unify → score.score → paired.paired → report
"""

from .deferred import paired_bootstrap, verify_resources
from .manifest import build, from_rows, predictions_from_rows
from .paired import by_phenotype, check_margins, paired, transition
from .reconcile import unify
from .report import paired_document, scores_document, write_reports
from .score import (check_identities, completeness, macro_f1, patient_support,
                    score, structural_summary, summarise, unestimable)

__all__ = ["build", "from_rows", "predictions_from_rows", "unify",
           "score", "summarise", "macro_f1", "completeness", "patient_support",
           "check_identities", "unestimable", "structural_summary",
           "paired", "by_phenotype",
           "transition", "check_margins", "write_reports", "scores_document",
           "paired_document", "paired_bootstrap", "verify_resources",
           "evaluate"]


def evaluate(baseline, candidate, manifest):
    """核对 → 评分 → 配对 → 完整性。任何键的问题必须在算分之前拒绝。"""
    rows = unify(baseline, candidate, manifest)
    scores = score(rows, manifest["scope"])
    result = paired(rows, scores)
    check_margins(rows, scores, result)
    return {**scores, **result,
            "paired_by_phenotype": by_phenotype(rows, manifest["scope"]),
            "completeness": {run: completeness(rows, manifest, run)
                             for run in ("baseline", "candidate")}}
