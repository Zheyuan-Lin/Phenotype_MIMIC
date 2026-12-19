"""EvoPheno v1.0 —— 规范见 docs/EvoPheno_Implementation_v1.md。

四块,按"谁依赖谁"分:

    contract   三条状态轴、错误码、任务键 —— 共用的词汇表
    skills     S1–S5、S7 的纯函数:原文坐标系、输出合同、只读定义卡
    runtime    有状态的那一半:工作区生命周期、共享预算、调度器、事件记账
    scoring    独立评分器:清单、键核对、八格表与指标、配对比较、报告

依赖单向:skills 只用 contract,runtime 用 skills,**scoring 谁也不用**。
所以评分器能在 Agent 存在之前单独验收 —— 规范 §4.2 的两份夹具正是分开的。

顶层按需导出。`from evopheno import score` 可用,但 `import evopheno.scoring`
**不会**把 skills 和 runtime 拉进来:父包的 __init__ 如果直接 import 三个子包,
导入任何一个都会连带另外两个,那条独立性就只剩文档上的说法了。
"""

import importlib

from .contract import (CLASSES, FINAL_STATES, PHENOTYPES, DataError, classify,
                       fail, rows_digest)

#: 名字 → 它住在哪个子包。按需解析,不在 import 时就把三个子包都拉进来。
_HOMES = {
    "skills": ("units", "all_units", "search", "context", "coverage", "digest",
               "validate", "submit", "Library", "make_card", "card_digest",
               "BASIS_RULES", "NO_MENTION_POLICIES"),
    "runtime": ("Workspace", "Budget", "Scheduler", "expected_tasks",
                "disabled_tasks", "replay", "EVENT_KINDS", "TECHNICAL_REASONS"),
    "scoring": ("build", "from_rows", "predictions_from_rows", "unify", "score",
                "summarise", "macro_f1", "completeness", "patient_support",
                "check_identities", "unestimable", "structural_summary",
                "paired", "by_phenotype",
                "transition", "check_margins", "bind", "write_reports",
                "scores_document", "paired_document", "evaluate",
                "manifest_digest",
                "paired_bootstrap", "verify_resources"),
}
_WHERE = {name: sub for sub, names in _HOMES.items() for name in names}

__all__ = ["skills", "runtime", "scoring", "CLASSES", "FINAL_STATES",
           "PHENOTYPES", "DataError", "classify", "fail", "rows_digest",
           *_WHERE]


def __getattr__(name):
    if name in ("skills", "runtime", "scoring"):
        return importlib.import_module(f".{name}", __name__)
    if name in _WHERE:
        return getattr(importlib.import_module(f".{_WHERE[name]}", __name__), name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def __dir__():
    return sorted(__all__)
