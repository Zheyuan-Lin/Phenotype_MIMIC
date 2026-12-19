"""运行时 —— 规范 §1.1、§1.2、§2.5。

有状态的那一半:工作区的生命周期、共享预算、调度器与事件记账。基础技能本身是
纯函数,挂在 evopheno.skills 下。

一个工作区只装**一份小结**和**一个表型定义**,随任务销毁 —— 所以"即使同一患者
也不读其他住院"不是纪律而是结构:工作区里没有别的文书。
"""

from .ledger import EVENT_KINDS, TECHNICAL_REASONS, replay
from .scheduler import (PENDING, RUNNING, Scheduler, disabled_tasks,
                        expected_tasks)
from .budget import BUDGET_FIELDS, LIMIT_FIELDS, Budget
from .policy import ABLATIONS, OPTIONAL_SKILLS, Policy, designed
from .workspace import EVIDENCE_ROLES, REVIEW_FINDINGS, ReviewBranch, Workspace

__all__ = ["Workspace", "ReviewBranch", "Budget", "BUDGET_FIELDS", "LIMIT_FIELDS",
           "EVIDENCE_ROLES", "REVIEW_FINDINGS", "Scheduler",
           "expected_tasks", "disabled_tasks", "PENDING", "RUNNING",
           "replay", "EVENT_KINDS", "TECHNICAL_REASONS",
           "Policy", "designed", "ABLATIONS", "OPTIONAL_SKILLS"]
