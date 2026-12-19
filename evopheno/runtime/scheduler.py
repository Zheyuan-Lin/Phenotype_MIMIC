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

from ..contract import (FINAL_STATES, TERMINAL_REASONS, check_split, fail)
from .budget import Budget
from .workspace import Workspace

PENDING, RUNNING = "PENDING", "RUNNING"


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

    def __init__(self, manifest, library, run_id, criteria=None):
        library.covers(manifest["scope"])
        meta = manifest["meta"]
        if run_id not in (meta["baseline_run_id"], meta["candidate_run_id"]):
            fail(f"运行号 {run_id!r} 不在清单声明的两个之内")
        check_split(meta["split"], allow_fixture=True)
        # §01.2:传给 Scheduler 的必须是**裁剪后的投影**。带着金标进来、再靠
        # "我不访问那个键"来隔离,能证明的只是代码里没有显式读取。
        if "gold" in manifest:
            fail("清单含 gold —— 预测侧只能收裁剪投影,"
                 "用 scoring.manifest.projection() 先剥掉参考")
        self.manifest = manifest
        self.library = library
        self.run_id = run_id
        # S10 的冻结条件集(`skills.criteria.load` 的产物)。不给就是没加载 ——
        # A0 的 `verify_criteria` 会在工作区里拒绝,**不会**退化成现切条件。
        self.criteria = criteria
        self.state = {(t["doc_key"], t["phenotype"]): PENDING
                      for t in expected_tasks(manifest)}
        self.terminal = {}
        self._reason = {}
        self._receipt = {}        # 任务 → 一次通过校验的提交摘要
        self._attempts = {}       # 任务 → 提交历程,用于区分结构失败与临床结果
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
        """按 (运行, 任务) 建**唯一**预算。父子分支共用这一份。

        校验与登记在同一段临界区里 —— 分开的话两个线程能同时通过"还没登记"
        的检查,后一个把前一个覆盖掉,而拿着前一份的调用方还在照常花
        (code review 2026-12-19;窗口很窄,未能实测复现)。
        """
        with self._lock:
            key = self._resolve_locked(holder)
            if key not in self._budget:
                self._budget[key] = Budget(**caps)
            return self._budget[key]

    def _resolve(self, holder):
        with self._lock:
            return self._resolve_locked(holder)

    def _resolve_locked(self, holder):
        """接受 Lease 或任务键,返回任务键并核对凭证仍然有效。**调用方须持锁。**

        键也能用,因为可信执行器就在同一进程里;但凭证**过期或不属于本调度器就
        不认** —— 终态写下后凭证即失效,过期持有者禁止写入。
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
        with self._lock:
            key = self._resolve_locked(holder)
            if self.state.get(key) != RUNNING:
                fail(f"{key[0]}/{key[1]} 尚未领取(当前 {self.state.get(key)})")
            if key in self._issued:
                fail(f"{key[0]}/{key[1]} 已发过工作区 —— 同一任务只能有一份预算,"
                     "再发一个等于把耗尽的额度清零")
            # 检查、构造、登记全在同一段临界区里。登记放在锁外会让两个线程同时
            # 通过检查(审查 2026-12-18 用 Library.read 上的屏障强制出过这个交错);
            # 放在构造**之前**则会让一次被拒的签发(坏哈希、空正文)白占掉唯一名额。
            return self._issue_locked(key, raw, budget)

    def _issue_locked(self, key, raw, budget):
        """**调用方须持锁。** 构造成功才登记,所以被拒的签发不占名额。"""
        notes = self.manifest.get("note_sha256")
        if notes is not None and key[0] not in notes:
            fail(f"清单声明要核验原文版本,但缺 {key[0]} 的哈希 —— "
                 "摘要缺失或不一致都应阻断批次,不能跳过校验")
        registered = self._budget.get(key)
        if registered is not None and budget is not None and budget is not registered:
            fail(f"{key[0]}/{key[1]} 已登记预算(上限 {registered.caps}),"
                 "不接受另一份 —— 整个任务只有一份额度,换一份等于把耗尽的清零")
        allowance = registered if registered is not None else budget
        if allowance is None:
            fail(f"{key[0]}/{key[1]} 没有预算 —— 先调 Scheduler.budget(lease, …)。"
                 "不给默认值是刻意的:悄悄发一份全 0 或无限的额度都会让"
                 "「预算耗尽」这件事失去意义")
        ws = Workspace(key[0], raw, self.library.read(key[1]), allowance,
                       note_sha256=notes[key[0]] if notes else None,
                       criteria=self.criteria,
                       on_submit=lambda result, shown: self._record(key, result, shown))
        # 登记放在构造**之后**:一次被拒的签发(坏哈希、空正文)不该占掉唯一名额,
        # 也不该把它带来的预算登记成这个任务的那一份。
        self._budget.setdefault(key, allowance)
        self._issued.add(key)
        return ws

    def commit(self, lease_or_key, outcome, *, reason=None):
        """写唯一终态。幂等按 (终态, 原因, 提交摘要) 三者全同。

        语义标签必须来自一次通过校验的提交 —— **不信任 outcome 字符串**。
        技术失败不需要回执:超时本来就没有合格提案。
        """
        # 原先只从凭证里取出 key 就不管了,于是另一个调度器的凭证也能写进来
        # (审查 2026-12-18)。所有权必须**在写事务里**核。
        with self._lock:
            key = self._resolve_locked(lease_or_key)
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

        **终态写下后证据就冻结了。** 原先终态之后再提交仍会改掉回执里的摘要,
        于是审计表在出表后还会变(审查 2026-12-18)。
        """
        if key in self.terminal:
            fail(f"{key[0]}/{key[1]} 已有终态,证据已冻结,不接受新的提交")
        # §05.2:「若需要区分输出修复与临床收益,另报首次合法提案、结构失败和
        # 修复后成功数」。不记这三项,D 与 V0 的 F1 差里就混着格式修复 ——
        # 实测同一份临床判断能因引文写法在两条臂上得到不同终态。
        history = self._attempts.setdefault(
            key, {"attempts": 0, "structural_rejections": 0,
                  "first_proposal_valid": None, "rejections": [],
                  "labels": [], "first_readable_label": None})
        history["attempts"] += 1
        valid = result.get("error_code") is None
        # **记下每次提案的标签**。改格式和改判断是两件事:坏引文的 POS 改成 NEG
        # 曾被记成「修复成功」(审查 2026-12-19),那其实是重新判断,不是修格式。
        label = result.get("proposed_label")
        history["labels"].append(label)
        if label is not None and history["first_readable_label"] is None:
            history["first_readable_label"] = label
        if history["first_proposal_valid"] is None:
            history["first_proposal_valid"] = valid
        if not valid:
            history["structural_rejections"] += 1
            history["rejections"].append(result["error_code"])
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
        """§4.1 `predictions.parquet` 的行。**不含金标**,不含患者键。

        清单声明了原文哈希时**多带 `note_sha256` 一列**。少了这列,启用哈希核验的
        受控运行能跑完却评不了分 —— 正文照着哈希取了,到评分器却无从核验
        (审查 2026-12-19)。列集由清单决定,不由调用方选。
        """
        left = self.outstanding()
        if left:
            fail(f"还有 {len(left)} 条任务未终结:{left[:3]} —— "
                 "不能把缺行直接补成 FAIL")
        notes = self.manifest.get("note_sha256")
        rows = []
        for d, p in sorted(self.terminal):
            row = {"run_id": self.run_id, "split": self.manifest["meta"]["split"],
                   "doc_key": d, "phenotype": p, "final_state": self.terminal[d, p]}
            if notes is not None:
                row["note_sha256"] = notes[d]
            rows.append(row)
        return rows

    def audit_rows(self):
        """受控审计表 —— 五字段投影重建不了证据、费用和停止原因(§4.1)。

        另带 §05.2 要求的三项,用来把**输出修复**与**临床收益**分开:
        `first_proposal_valid` 首次提案是否结构合格、`structural_rejections`
        被拒次数、`repaired_after_rejection` 是否先被拒后又成功。
        """
        rows = []
        for d, p in sorted(self.terminal):
            key = (d, p)
            history = self._attempts.get(key) or {}
            final = self.terminal[key]
            rejections = history.get("structural_rejections", 0)
            labels = [x for x in history.get("labels", ()) if x is not None]
            # 纯格式修复 = 被拒过、最终成功、**且标签自始至终没变**。
            label_stable = len(set(labels)) <= 1 if labels else None
            rows.append({
                "run_id": self.run_id, "doc_key": d, "phenotype": p,
                "final_state": final,
                "stop_reason": self._reason.get(key),
                "last_validation_error": (self._receipt.get(key) or {})
                .get("error_code"),
                "submission_digest": (self._receipt.get(key) or {}).get("digest"),
                "submission_attempts": history.get("attempts", 0),
                "first_proposal_valid": history.get("first_proposal_valid"),
                "structural_rejections": rejections,
                "rejection_codes": list(history.get("rejections", ())),
                "first_readable_label": history.get("first_readable_label"),
                "proposed_labels": list(history.get("labels", ())),
                "label_stable_across_attempts": label_stable,
                # 只有标签没变才算「纯格式修复」
                "format_repair_succeeded": bool(rejections) and final != "FAIL"
                and label_stable is True,
                # 标签变过的,是重新判断,单列
                "rejudged_after_rejection": bool(rejections) and final != "FAIL"
                and label_stable is False,
                "repaired_after_rejection": bool(rejections) and final != "FAIL",
                "budget_used": dict(self._budget[key].used)
                if key in self._budget else None})
        return rows

    def run_manifest(self, *, model, budget, roles, feedback, role=None,
                     policy=None):
        """§4.1 `run_manifest.json`。数据与定义版本从冻结清单来。

        `fingerprint` 三项要原样进报告 —— reconcile 靠它核两臂是否可比。

        `role` 与 `policy` 是 A0/A1 那一层的版本绑定(2026-12-19)。角色摘要
        **单独记**:全局 `prompts_digest` 一变,从没动过的 V0、D、Z 也跟着变,
        于是"谁改了"答不上来。策略摘要记的是 A1 相对 A0 唯一允许变的那一样东西。
        """
        from ..skills import prompts
        meta = self.manifest["meta"]
        return {"run_id": self.run_id, "model": model,
                "role": role,
                "role_digest": prompts.role_digest(role) if role else None,
                "policy": policy.record() if policy is not None else None,
                # 摘要取自加载结果本身,不在这里另算 —— 另算就可能算的是另一份。
                "criteria_digest": (self.criteria or {}).get("digest"),
                "fingerprint": {
                    "definitions_sha256": (self.manifest.get("fingerprint") or {})
                    .get("definitions_sha256"),
                    "prompts_digest": prompts.registry_digest(),
                    "model_fingerprint": model.get("served_model_id")
                    if isinstance(model, dict) else str(model)},
                "prompts_digest": prompts.registry_digest(),
                "dataset_version": meta["dataset_version"],
                "split": meta["split"],
                "reference_sha256": meta["reference_sha256"],
                "task_scope": list(self.manifest["scope"]),
                "expected_keys": self.manifest["k"],
                "disabled_keys": len(self.manifest.get("disabled", ())),
                "definition_revisions": self.library.revisions(),
                "budget": dict(budget.caps), "roles": roles,
                "feedback_policy": feedback}
