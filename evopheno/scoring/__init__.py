"""独立评分器 —— 规范 §3。

**先锁分母,再看结果。** 分母来自 manifest(受控区的启用任务清单 + 封存参考),
不是收到的行数;参考由评分器从封存表关联,预测不携带 gold 也不携带患者身份。

    manifest.build → reconcile.unify → score.score → paired.paired → report
"""

from .deferred import paired_bootstrap, verify_resources
from .manifest import (build, from_rows, manifest_digest,
                       predictions_from_rows)
from .paired import by_phenotype, check_margins, paired, transition
from .reconcile import unify
from .report import (bind, paired_document, scores_document,
                     write_reports)
from .score import (check_identities, completeness, macro_f1, patient_support,
                    score, structural_summary, summarise, unestimable)

__all__ = ["build", "from_rows", "manifest_digest", "predictions_from_rows",
           "unify",
           "score", "summarise", "macro_f1", "completeness", "patient_support",
           "check_identities", "unestimable", "structural_summary",
           "paired", "by_phenotype",
           "transition", "check_margins", "bind", "write_reports",
           "scores_document",
           "paired_document", "paired_bootstrap", "verify_resources",
           "evaluate"]


def evaluate(baseline, candidate, manifest, *, fingerprints):
    """核对 → 评分 → 配对 → 完整性。任何键的问题必须在算分之前拒绝。

    Args:
        fingerprints: `{run_id: {definitions_sha256, prompts_digest,
            model_fingerprint}}`,取自两份 run_manifest。**必传** ——
            原先它是 `unify` 的可空参数而 `evaluate` 根本不传,于是整条
            默认路径一次都不核定义版本、提示词和模型(审查 2026-12-19)。
            离线夹具若确实没有指纹,显式传 `None` 并自认跳过校验。
    """
    rows = unify(baseline, candidate, manifest, fingerprints=fingerprints)
    scores = score(rows, manifest["scope"])
    result = paired(rows, scores)
    check_margins(rows, scores, result)
    return {**scores, **result,
            # 把分母的来源刻进结果,报告端据此拒绝换清单(审查 2026-12-19)
            "manifest_digest": manifest_digest(manifest),
            "paired_by_phenotype": by_phenotype(rows, manifest["scope"]),
            "completeness": {run: completeness(rows, manifest, run)
                             for run in ("baseline", "candidate")}}
