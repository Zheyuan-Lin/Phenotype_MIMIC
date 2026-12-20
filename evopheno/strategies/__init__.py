"""策略:单任务输入 + 受限调用接口 → 二元提交或失败(docs 03)。

策略是 `async (task, ctx) -> Outcome`。Z 直接请求;默认 Agent 可自主选择技能
或提交;复核是包在任一策略外面的一层。新的多轮策略写成同样签名的函数即可。
"""

from .agent import agent
from .arbitrate import arbitrate
from .review import with_review
from .zeroshot import zeroshot

STRATEGIES = {"zeroshot": zeroshot, "agent": agent}


def build(config, opinions=None):
    """opinions 只给 arbitrate:{"primary": 预测, "reviewer": 预测}。"""
    if config.strategy == "arbitrate":
        return arbitrate(opinions, config.seed)
    strategy = STRATEGIES[config.strategy]
    return with_review(strategy, config.review) if config.review else strategy
