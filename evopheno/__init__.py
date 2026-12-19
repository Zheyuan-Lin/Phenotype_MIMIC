"""EvoPheno v3 —— 设计见 docs/01–07。

    core        表型、终态、标签解析
    data        受控名册 → 任务清单;参考只给评分器
    config      run.json
    client      模型客户端:路由、身份、上下文、完成原因;不重试
    task        单任务输入、预算、受限调用接口
    strategies  Z、默认 Agent、独立复核
    skills      原文坐标、定义卡、S8–S10
    runner      异步派发、单写入者、续跑
    scoring     独立评分:K/N/A、F1、配对、患者级 bootstrap

依赖方向:scoring 只用 core。
"""

from .core import FINAL_STATES, PHENOTYPES, ConfigBlocked, DataError

__all__ = ["PHENOTYPES", "FINAL_STATES", "DataError", "ConfigBlocked"]
