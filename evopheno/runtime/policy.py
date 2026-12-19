"""Agent 策略 —— A0 与 A1 **唯一**的差异载体(2026-12-19 的方案决定)。

四层里只有最上面一层可进化:

| 层 | A0 | A1 第一阶段 |
|---|---|---|
| Runtime | 冻结 | 冻结 |
| 定义卡 | 冻结 | 冻结 |
| 技能库 | 冻结 | 冻结 |
| **Agent Policy** | 冻结 | **可进化** |

所以 A0 与 A1 共用 `a0` 角色:权限、定义、裁判、预算逐项相同,差别只在这里的
版本号上。审查对 A1 的约束原文是「只在 Build 根据错误编辑版本化策略……不修改
定义、裁判、权限或预算」——本模块把这四条做成**结构约束**:

* `enabled_skills` 只能是 `ALLOWED_ACTIONS["a0"]` 的子集,**不能是超集** ——
  一个能给自己加工具的优化器改的就不只是策略了。
* 出现 `budget`、`definitions`、`no_mention`、`validator`、`split`、`reference`
  这类键一律拒绝,而不是读进来忽略掉:忽略会让下一轮再写一次。
* `kind="evolved"` 必须带 `parent_id`,否则进化谱系断在这里,失败回退无从谈起。

消融臂也是策略:`A0-Base`(不给高级技能)、`A0-Discovery`、`A0-Events`、
`A0-Verification`、`A0-Full` 都是预注册的 `designed` 策略,**不是**另一个角色,
也不是另一套运行时。审查要求的「不能按实际是否调用来分组」因此是自然的 ——
分组看的是策略里写了什么,不是模型那一次用没用。
"""

import hashlib
import json

from ..contract import fail
from ..skills import prompts

#: 策略的字段。`prompt_block` 是追加在角色模板之后的那一段,A1 改的就是它。
POLICY_FIELDS = ("policy_id", "parent_id", "kind", "prompt_block",
                 "enabled_skills", "max_steps", "repair_attempts")

KINDS = ("designed", "evolved")

#: 高级技能。`enabled_skills` 只管这三项 —— 基础工具 S1–S5 与 submit 是**合同的
#: 一部分**,不是可选项:把 read_note 关掉的那个配置已经不是同一个实验了。
OPTIONAL_SKILLS = ("discover_evidence", "analyze_events", "verify_criteria")

#: 基础动作:每个策略都有,不可裁剪。
BASE_ACTIONS = ("read_definition", "read_note", "search_note", "read_context",
                "record_evidence", "submit")

#: **策略不得触碰的东西。** 写进来就是拒绝,不是忽略。
FORBIDDEN_POLICY_KEYS = frozenset({
    "budget", "caps", "definitions", "definition", "no_mention", "card",
    "validator", "judge", "split", "reference", "gold", "role",
    "allowed_actions", "model", "gateway", "criteria",
})


class Policy:
    """一份冻结的策略。构造成功即合法;没有任何修改接口。"""

    __slots__ = POLICY_FIELDS + ("allowed_actions",)

    def __init__(self, **fields):
        leaked = sorted(set(fields) & FORBIDDEN_POLICY_KEYS)
        if leaked:
            fail(f"策略含不得由策略决定的字段 {leaked} —— 定义、裁判、权限和预算"
                 "不随策略变,否则 A1 对 A0 的差里混着一个没人声明过的配置差异")
        unknown = sorted(set(fields) - set(POLICY_FIELDS))
        if unknown:
            fail(f"策略含未知字段 {unknown},可选 {list(POLICY_FIELDS)}")
        missing = [f for f in ("policy_id", "kind") if not fields.get(f)]
        if missing:
            fail(f"策略缺字段 {missing}")

        self.policy_id = str(fields["policy_id"]).strip()
        if not self.policy_id:
            fail("policy_id 不能为空白 —— 它要进 run_manifest")
        self.kind = fields["kind"]
        if self.kind not in KINDS:
            fail(f"策略类别非法:{self.kind!r},只允许 {list(KINDS)}")
        self.parent_id = fields.get("parent_id")
        if self.kind == "evolved" and not self.parent_id:
            fail(f"{self.policy_id} 是进化出来的策略却没有 parent_id —— "
                 "每轮要保留父版本、改动和回放结果,失败才回退得了")
        if self.kind == "designed" and self.parent_id:
            fail(f"{self.policy_id} 是人工设计的策略,不该有 parent_id")

        block = fields.get("prompt_block") or ""
        if not isinstance(block, str):
            fail(f"prompt_block 必须是字符串,收到 {type(block).__name__}")
        self.prompt_block = block

        skills = fields.get("enabled_skills")
        skills = tuple(OPTIONAL_SKILLS if skills is None else skills)
        stray = sorted(set(skills) - set(OPTIONAL_SKILLS))
        if stray:
            fail(f"策略想启用 {stray},但可选技能只有 {list(OPTIONAL_SKILLS)} —— "
                 "基础工具不可裁剪,角色白名单之外的动作更不能由策略加进来")
        if len(set(skills)) != len(skills):
            fail(f"{self.policy_id} 的 enabled_skills 有重复项:{list(skills)}")
        self.enabled_skills = tuple(s for s in OPTIONAL_SKILLS if s in set(skills))

        self.max_steps = _positive(fields.get("max_steps", 12), "max_steps")
        self.repair_attempts = _non_negative(
            fields.get("repair_attempts", 1), "repair_attempts")

        # 实际发给模型的动作白名单 = 基础动作 + 本策略启用的高级技能,
        # 并且**按角色白名单过一遍** —— 两处都允许才算允许。这一句防的不是模型
        # 而是我们自己:`BASE_ACTIONS` 或 `OPTIONAL_SKILLS` 与角色白名单改漂了,
        # 策略就会静默少发一个动作,而"模型没用那个工具"看起来和"模型用不了"一样。
        role = set(prompts.ALLOWED_ACTIONS["a0"])
        wanted = set(BASE_ACTIONS) | set(self.enabled_skills)
        absent = sorted(wanted - role)
        if absent:
            fail(f"a0 角色白名单里没有 {absent} —— 策略不能创造动作")
        self.allowed_actions = tuple(a for a in prompts.ALLOWED_ACTIONS["a0"]
                                     if a in wanted)

    def digest(self):
        """策略摘要 —— 进 run_manifest。改一个字就变。"""
        payload = json.dumps(
            {"policy_id": self.policy_id, "parent_id": self.parent_id,
             "kind": self.kind, "prompt_block": self.prompt_block,
             "enabled_skills": list(self.enabled_skills),
             "max_steps": self.max_steps,
             "repair_attempts": self.repair_attempts},
            sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]

    def record(self):
        """写进 run_manifest 的那一段。"""
        return {"policy_id": self.policy_id, "parent_id": self.parent_id,
                "kind": self.kind, "digest": self.digest(),
                "enabled_skills": list(self.enabled_skills),
                "allowed_actions": list(self.allowed_actions),
                "max_steps": self.max_steps,
                "repair_attempts": self.repair_attempts,
                "prompt_block_sha256": hashlib.sha256(
                    self.prompt_block.encode("utf-8")).hexdigest()[:16]}

    def system(self):
        """角色模板 + 策略段。策略段为空时**逐字等于**角色模板本身。"""
        base = prompts.system_for("a0")
        return f"{base}\n\n{self.prompt_block}" if self.prompt_block else base


def _positive(value, what):
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        fail(f"{what} 必须是正整数,收到 {value!r}")
    return value


def _non_negative(value, what):
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        fail(f"{what} 必须是非负整数,收到 {value!r}")
    return value


#: 预注册的消融臂(审查计划 4:「先在同模型等预算下切换整个可选技能模块,
#: 看到净收益再逐项移除验证」)。A0-Full 是主臂,其余四个是消融。
ABLATIONS = {
    "A0-Base": (),
    "A0-Discovery": ("discover_evidence",),
    "A0-Events": ("analyze_events",),
    "A0-Verification": ("verify_criteria",),
    "A0-Full": OPTIONAL_SKILLS,
}


def designed(policy_id, **overrides):
    """按名字取一个预注册的消融策略。"""
    if policy_id not in ABLATIONS:
        fail(f"没有预注册的策略 {policy_id!r},可选 {sorted(ABLATIONS)}")
    return Policy(policy_id=policy_id, kind="designed",
                  enabled_skills=ABLATIONS[policy_id], **overrides)
