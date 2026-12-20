"""实验配置 —— 一份 run.json 描述一次运行(docs 05「建议的最小文件集合」)。

配置一旦写进运行目录即冻结:续跑时配置摘要必须一致,否则另起运行号(R2)。
"""

import dataclasses
import hashlib
import json

from .core import SPLITS, fail

STRATEGIES = ("zeroshot", "agent", "arbitrate")

#: 复核分歧时的裁决方式,须在运行前登记(docs 04)。
#: `reviewer`:采纳复核答案。`adjudicate`:再开一次知情裁决调用。
DISAGREEMENT_RULES = ("reviewer", "adjudicate")

DEFAULT_BUDGET = {"model_requests": 1, "tool_steps": 0,
                  "input_tokens": 200_000, "output_tokens": 4_096}


@dataclasses.dataclass(frozen=True)
class Review:
    role: str = "reviewer"
    on_disagree: str = "reviewer"


@dataclasses.dataclass(frozen=True)
class RunConfig:
    run_id: str
    split: str
    strategy: str
    #: 角色 → 端点别名。至少有 `main`;复核用 `reviewer`/`adjudicator`。
    models: dict
    parent_id: str = None
    #: 改动来源:human / optimizer。记录事实,不影响执行。
    source: str = "human"
    #: 唯一有意改变的部分,一句话(docs 02 比较登记表)。
    change: str = ""
    decoding: dict = dataclasses.field(
        default_factory=lambda: {"temperature": 0.0, "max_tokens": 256})
    budget: dict = dataclasses.field(default_factory=lambda: dict(DEFAULT_BUDGET))
    #: 每个端点同时在途的请求上限,含复核与嵌套调用。
    concurrency: int = 8
    #: 默认 Agent 可用的技能名(skills.tools.TOOLS 的子集)。
    skills: tuple = ()
    #: 追加在角色模板之后的策略文本。优化器改的就是它。
    prompt_block: str = ""
    review: Review = None
    seed: int = None
    #: Test 必须在全部方案冻结后才能跑。
    frozen: bool = False
    cards: str = "controlled/frozen_cards.json"
    criteria: str = None
    #: 仅 arbitrate:两份已完成运行的目录 {"primary": …, "reviewer": …}。
    #: 缓存意见是预测产物,永远不是参考。
    opinions: dict = None

    def __post_init__(self):
        if not self.run_id or "/" in self.run_id:
            fail(f"run_id 非法:{self.run_id!r}")
        if self.split not in SPLITS + ("synthetic",):
            fail(f"分区非法:{self.split!r}")
        if self.split == "test" and not self.frozen:
            fail("Test 只在方案冻结后运行:配置须显式 frozen=true(验收 D6)")
        if self.strategy not in STRATEGIES:
            fail(f"策略非法:{self.strategy!r},可选 {STRATEGIES}")
        if "main" not in self.models:
            fail("models 必须给出 main 角色")
        if self.strategy == "zeroshot" and self.skills:
            fail("Z 不调工具")
        if self.strategy == "zeroshot" and not self.review and self.budget["model_requests"] != 1:
            fail("Z 只发一次请求:model_requests 必须为 1")
        if self.review:
            if self.review.on_disagree not in DISAGREEMENT_RULES:
                fail(f"裁决方式非法:{self.review.on_disagree!r}")
            needed = {self.review.role} | (
                {"adjudicator"} if self.review.on_disagree == "adjudicate" else set())
            if needed - set(self.models):
                fail(f"复核需要角色 {sorted(needed)} 的模型")
        unknown = set(self.budget) - set(DEFAULT_BUDGET)
        if unknown:
            fail(f"预算含未知字段 {sorted(unknown)}")
        if self.strategy == "arbitrate":
            if not self.opinions or set(self.opinions) != {"primary", "reviewer"}:
                fail("arbitrate 需要 opinions = {primary: 运行目录, reviewer: 运行目录}")
            if self.skills or self.review:
                fail("arbitrate 不调工具,也不再套复核")
            if self.budget["model_requests"] != 1:
                fail("arbitrate 只在分歧时发一次请求:model_requests 必须为 1")
        elif self.opinions:
            fail("只有 arbitrate 使用 opinions")
        if "verify_criteria" in self.skills and not self.criteria:
            fail("开放 verify_criteria 需要冻结条件集 criteria")

    @classmethod
    def load(cls, blob):
        blob = dict(blob)
        if blob.get("review"):
            blob["review"] = Review(**blob["review"])
        blob["skills"] = tuple(blob.get("skills", ()))
        blob["budget"] = {**DEFAULT_BUDGET, **blob.get("budget", {})}
        return cls(**blob)

    def record(self):
        out = dataclasses.asdict(self)
        out["skills"] = list(self.skills)
        if out["opinions"] is None:
            # 非 arbitrate 配置不记这一项,已有运行的 config_digest 因而不变,续跑不受影响
            del out["opinions"]
        return out

    def digest(self):
        blob = json.dumps(self.record(), sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(blob.encode()).hexdigest()[:16]
