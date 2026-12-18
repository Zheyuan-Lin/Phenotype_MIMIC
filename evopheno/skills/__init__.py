"""七项基础能力 —— 规范 §2.2。

S1 读定义、S2 读原文、S3 搜索、S4 回读是**确定性读取**;S5 存模型提出的证据
关系;S7 只验合同。S6 复核由调用方按需发起,不是必经步骤,所以不在这里。

这一层**不写死任何临床顺序**("先找药,再看病史"之类)。那属于学习出来的技能,
要另记人工技能版本,与基础层分开版本化。
"""

from .definitions import CARD_FIELDS, Library, card_digest, make_card
from .text import all_units, context, coverage, digest, search, units
from .validate import BASIS_RULES, NO_MENTION_POLICIES, submit, validate

__all__ = ["units", "all_units", "search", "context", "coverage", "digest",
           "validate", "submit", "BASIS_RULES", "NO_MENTION_POLICIES",
           "Library", "make_card", "card_digest", "CARD_FIELDS"]
