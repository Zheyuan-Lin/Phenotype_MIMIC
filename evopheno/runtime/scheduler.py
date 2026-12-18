"""任务调度器与生命周期 —— 规范 §1.1、§1.2。

**先生成清单再运行。** 预期任务清单来自冻结的 manifest,不是跑完之后数出来的 ——
从成功响应倒推研究样本是明令禁止的。

**预测端不可见参考值及缺失掩码。** 本文件任何地方都不读 manifest["gold"]。

生命周期:PENDING → RUNNING → POS / NEG / UNKNOWN / FAIL。按审查 2026-12-18
补齐三条绑定:

* **领取凭证。** 只有 PENDING 能领;领取发一张 Lease,工作区由它发出,提交要出示它。
  原先 PENDING 可以直接 commit、RUNNING 可以重复 claim。
* **校验回执。** 语义标签只能来自一次通过校验的提交,commit 不信任 outcome 字符串。
  技术失败不需要回执 —— 超时本来就没有合格提案。
* **一个任务一份预算。** 预算由调度器按 (运行, 任务) 建一次,第二个工作区直接拒绝,
  否则换个新 Budget 就能把耗尽的额度清零。

幂等按 (终态, 原因, 提交摘要) 三者全同才算,所以先报 FAIL/TIMEOUT 再报
FAIL/BUDGET 会冲突而不是被当成重放。
"""

import hashlib
import threading

from ..contract import FINAL_STATES, TERMINAL_REASONS, fail
from .budget import Budget
from .workspace import Workspace

PENDING, RUNNING = "PENDING", "RUNNING"

#: 允许出现未定稿定义卡(`no_mention = PENDING`)的分区。只给合成模式。
PROVISIONAL_SPLITS = ("fixture", "synthetic")


def expected_tasks(manifest):
    """冻结清单 → 预期任务清单。只有 ENABLED 进来。

    DISABLED 的键**留在总清单里标为 DISABLED**,不发请求、不算失败(§1.3)。
    """
    return [{"doc_key": d, "phenotype": p, "task_state": "ENABLED",
             "split": manifest["meta"]["split"]}
            for d, p in sorted(manifest["keys"])]


def disabled_tasks(manifest):
    return [{"doc_key": d, "phenotype": p, "task_state": "DISABLED",
             "split": manifest["meta"]["split"]}
            for d, p in sorted(manifest.get("disabled", ()))]


class Lease:
    """一次领取。工作区由它发出,提交要出示它。过期持有者禁止写入。"""

    __slots__ = ("run_id", "key", "generation", "nonce")

    def __init__(self, run_id, key, generation):
        self.run_id, self.key, self.generation = run_id, key, generation
        self.nonce = hashlib.sha256(
            f"{run_id}\x1f{key[0]}\x1f{key[1]}\x1f{generation}".encode()
        ).hexdigest()[:16]


def submission_digest(key, proposal_evidence, shown):
    """提交内容的规范摘要。幂等要求它也相同 —— 只比终态会把两种不同的失败
    当成同一次重放。"""
    payload = "\x1f".join([
        key[0], key[1],
        "\x1e".join(f"{u}:{a}:{b}" for u, a, b in sorted(proposal_evidence)),
        "\x1e".join(sorted(set(shown)))])
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


class Scheduler:
    """登记预期任务、发工作区、收终态。**只有它持有完整任务清单**(§4.1)。"""

    def __init__(self, manifest, library, run_id):
        library.covers(manifest["scope"])
        meta = manifest["meta"]
        if run_id not in (meta["baseline_run_id"], meta["candidate_run_id"]):
            fail(f"运行号 {run_id!r} 不在清单声明的两个之内")
        provisional = library.provisional()
        if provisional and meta["split"] not in PROVISIONAL_SPLITS:
            fail(f"分区 {meta['split']!r} 上仍有未定稿的定义卡 {provisional} —— "
                 "待核对的表型只能跑合成测试,禁止作为正式评测")
        self.manifest = manifest
        self.library = library
        self.run_id = run_id
        self.state = {(t["doc_key"], t["phenotype"]): PENDING
                      for t in expected_tasks(manifest)}
        self.terminal = {}
        self._reason = {}
        self._receipt = {}        # 任务 → 一次通过校验的提交摘要
        self._lease = {}
        self._budget = {}
        self._generation = {}
        self._issued = set()
        self._lock = threading.Lock()

    # ------------------------------------------------------------ 生命周期

    def claim(self, key):
        """领取一条任务:**只有 PENDING 能领**。返回 Lease。

        恢复不走这里 —— 重建后已提交的任务不得再领,未完成的要有单独的受控流程
        把剩余预算接上。
        """
        with self._lock:
            if key not in self.state:
                fail(f"{key} 不在预期任务清单里")
            if key in self.terminal:
                fail(f"{key[0]}/{key[1]} 已有终态 {self.terminal[key]},不再领取 —— "
                     "崩溃恢复先查已提交结果")
            if self.state[key] != PENDING:
                fail(f"{key[0]}/{key[1]} 已是 {self.state[key]},不能重复领取 —— "
                     "过期持有者禁止写入")
            self._generation[key] = self._generation.get(key, 0) + 1
            lease = Lease(self.run_id, key, self._generation[key])
            self._lease[key] = lease
            self.state[key] = RUNNING
            return lease

    def budget(self, holder, **caps):
        """按 (运行, 任务) 建**唯一**预算。父子分支共用这一份。"""
        key = self._resolve(holder)
        if key not in self._budget:
            self._budget[key] = Budget(**caps)
        return self._budget[key]

    def _resolve(self, holder):
        """接受 Lease 或任务键,返回任务键并核对凭证仍然有效。

        键也能用,因为可信执行器就在同一进程里;但凭证**过期就不认** ——
        终态写下后凭证即失效,过期持有者禁止写入。
        """
        if isinstance(holder, Lease):
            if self._lease.get(holder.key) is not holder:
                fail(f"{holder.key[0]}/{holder.key[1]} 的凭证已过期或不属于本调度器")
            if holder.run_id != self.run_id:
                fail(f"凭证属于运行 {holder.run_id!r},本调度器是 {self.run_id!r}")
            return holder.key
        if holder not in self.state:
            fail(f"{holder} 不在预期任务清单里")
        return holder

    def workspace(self, holder, raw, budget=None):
        """发一个只装这一份小结和这一个表型的工作区。

        正文由调用方从受控区按 doc_key 单篇取,**不列目录**。同一任务只发一次 ——
        第二次会把预算清零。
        """
        key = self._resolve(holder)
        if self.state.get(key) != RUNNING:
            fail(f"{key[0]}/{key[1]} 尚未领取(当前 {self.state.get(key)})")
        if key in self._issued:
            fail(f"{key[0]}/{key[1]} 已发过工作区 —— 同一任务只能有一份预算,"
                 "再发一个等于把耗尽的额度清零")
        notes = self.manifest.get("note_sha256")
        if notes is not None and key[0] not in notes:
            fail(f"清单声明要核验原文版本,但缺 {key[0]} 的哈希 —— "
                 "摘要缺失或不一致都应阻断批次,不能跳过校验")
        allowance = budget if budget is not None else self._budget.get(key)
        if allowance is None:
            fail(f"{key[0]}/{key[1]} 没有预算 —— 先调 Scheduler.budget(lease, …)。"
                 "不给默认值是刻意的:悄悄发一份全 0 或无限的额度都会让"
                 "「预算耗尽」这件事失去意义")
        self._budget.setdefault(key, allowance)
        ws = Workspace(key[0], raw, self.library.read(key[1]), allowance,
                       note_sha256=notes[key[0]] if notes else None,
                       on_submit=lambda result, shown: self._record(key, result, shown))
        self._issued.add(key)
        return ws

    def commit(self, lease_or_key, outcome, *, reason=None):
        """写唯一终态。幂等按 (终态, 原因, 提交摘要) 三者全同。

        语义标签必须来自一次通过校验的提交 —— **不信任 outcome 字符串**。
        技术失败不需要回执:超时本来就没有合格提案。
        """
        key = lease_or_key.key if isinstance(lease_or_key, Lease) else lease_or_key
        with self._lock:
            if key not in self.state:
                fail(f"{key} 不在预期任务清单里")
            if outcome not in FINAL_STATES:
                fail(f"终态非法:{outcome!r}")
            if self.state[key] == PENDING:
                fail(f"{key[0]}/{key[1]} 尚未领取,不能提交 —— 唯一终态必须绑定领取者")
            if outcome == "FAIL":
                if reason not in TERMINAL_REASONS:
                    fail(f"FAIL 必须带原因码,收到 {reason!r},"
                         f"只允许 {list(TERMINAL_REASONS)}")
            else:
                if reason is not None:
                    fail(f"{outcome} 不带原因码,收到 {reason!r}")
                receipt = self._receipt.get(key)
                if not receipt or not receipt.get("final_state"):
                    fail(f"{key[0]}/{key[1]} 没有通过校验的提交 —— "
                         "语义标签不能只凭一个字符串写入")
                elif receipt["final_state"] != outcome:
                    fail(f"{key[0]}/{key[1]} 的校验结果是 {receipt['final_state']},"
                         f"提交的却是 {outcome}")

            if key in self.terminal:
                same = (self.terminal[key] == outcome
                        and self._reason.get(key) == reason)
                if same:
                    return self.terminal[key]          # 幂等重放
                fail(f"{key[0]}/{key[1]} 已是 "
                     f"{self.terminal[key]}/{self._reason.get(key)},"
                     f"不接受冲突提交 {outcome}/{reason}")
            self.terminal[key] = outcome
            self._reason[key] = reason
            self.state[key] = outcome
            self._lease.pop(key, None)                 # 凭证用完即失效
            return outcome

    def _record(self, key, result, shown):
        """登记一次提交的结果。由它发出的工作区在 S7 之后回调,不由调用方自觉上报。

        合格的提交留下校验回执,commit 只认它;不合格的只留最后一次错误码,
        供审计表里的 `last_validation_error`。
        """
        if result.get("final_state") in (None, "FAIL"):
            self._receipt.setdefault(key, {})["error_code"] = result.get("error_code")
            return None
        digest = submission_digest(key, result.get("evidence", ()), shown)
        self._receipt[key] = {"final_state": result["final_state"],
                              "digest": digest,
                              "error_code": None}
        return digest

    # -------------------------------------------------------------- 出表

    def outstanding(self):
        """还没终结的任务。评分前非空即拒绝出报告(§1.2)。"""
        return sorted(k for k, s in self.state.items() if s in (PENDING, RUNNING))

    def predictions(self):
        """§4.1 `predictions.parquet` 的行。**不含金标**,不含患者键。"""
        left = self.outstanding()
        if left:
            fail(f"还有 {len(left)} 条任务未终结:{left[:3]} —— "
                 "不能把缺行直接补成 FAIL")
        return [{"run_id": self.run_id, "split": self.manifest["meta"]["split"],
                 "doc_key": d, "phenotype": p, "final_state": self.terminal[d, p]}
                for d, p in sorted(self.terminal)]

    def audit_rows(self):
        """受控审计表 —— 五字段投影重建不了证据、费用和停止原因(§4.1)。"""
        return [{"run_id": self.run_id, "doc_key": d, "phenotype": p,
                 "final_state": self.terminal[d, p],
                 "stop_reason": self._reason.get((d, p)),
                 "last_validation_error": (self._receipt.get((d, p)) or {})
                 .get("error_code"),
                 "submission_digest": (self._receipt.get((d, p)) or {})
                 .get("digest"),
                 "budget_used": dict(self._budget[d, p].used)
                 if (d, p) in self._budget else None}
                for d, p in sorted(self.terminal)]

    def run_manifest(self, *, model, budget, roles, feedback):
        """§4.1 `run_manifest.json`。数据与定义版本从冻结清单来。"""
        meta = self.manifest["meta"]
        return {"run_id": self.run_id, "model": model,
                "dataset_version": meta["dataset_version"],
                "split": meta["split"],
                "reference_sha256": meta["reference_sha256"],
                "task_scope": list(self.manifest["scope"]),
                "expected_keys": self.manifest["k"],
                "disabled_keys": len(self.manifest.get("disabled", ())),
                "definition_revisions": self.library.revisions(),
                "budget": dict(budget.caps), "roles": roles,
                "feedback_policy": feedback}
