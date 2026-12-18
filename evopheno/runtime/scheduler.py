"""任务调度器与生命周期 —— 规范 §1.1、§1.2。

**先生成清单再运行。** 预期任务清单来自冻结的 manifest,不是跑完之后数出来的 ——
从成功响应倒推研究样本是明令禁止的,而且那正是审查里"两侧同漏"能翻转结论的
根因。调度器因此只认 manifest 里的启用键。

**预测端不可见参考值及缺失掩码。** 本文件任何地方都不读 manifest["gold"];
把它交给预测进程的只有 doc_key、正文和定义。

生命周期:PENDING → RUNNING → POS / NEG / UNKNOWN / FAIL。提交幂等,相同提交
重放不重复计数,冲突提交硬失败。崩溃恢复先查已提交结果,未完成任务按原预算续跑。
"""

from ..contract import FINAL_STATES, fail
from .ledger import TECHNICAL_REASONS
from .workspace import Workspace

PENDING, RUNNING = "PENDING", "RUNNING"


def expected_tasks(manifest):
    """冻结清单 → 预期任务清单。只有 ENABLED 进来。

    DISABLED 的键**留在总清单里标为 DISABLED**,不发请求、不算失败(§1.3),
    所以这里按排序返回启用键,调用方另行登记停用键。
    """
    return [{"doc_key": d, "phenotype": p, "task_state": "ENABLED",
             "split": manifest["meta"]["split"]}
            for d, p in sorted(manifest["keys"])]


def disabled_tasks(manifest):
    return [{"doc_key": d, "phenotype": p, "task_state": "DISABLED",
             "split": manifest["meta"]["split"]}
            for d, p in sorted(manifest["disabled"])]


class Scheduler:
    """登记预期任务、发工作区、收终态。**只有它持有完整任务清单**(§4.1)。"""

    def __init__(self, manifest, library, run_id):
        library.covers(manifest["scope"])
        if run_id not in (manifest["meta"]["baseline_run_id"],
                          manifest["meta"]["candidate_run_id"]):
            fail(f"运行号 {run_id!r} 不在清单声明的两个之内")
        self.manifest = manifest
        self.library = library
        self.run_id = run_id
        self.state = {(t["doc_key"], t["phenotype"]): PENDING
                      for t in expected_tasks(manifest)}
        self.terminal = {}

    # ------------------------------------------------------------ 生命周期

    def claim(self, key):
        """领取一条任务:PENDING → RUNNING。已终结的任务不再发出。"""
        if key not in self.state:
            fail(f"{key} 不在预期任务清单里")
        if key in self.terminal:
            fail(f"{key[0]}/{key[1]} 已有终态 {self.terminal[key]},不再领取 —— "
                 "崩溃恢复先查已提交结果")
        self.state[key] = RUNNING
        return key

    def workspace(self, key, raw, budget):
        """发一个只装这一份小结和这一个表型的工作区。

        正文由调用方从受控区按 doc_key 单篇取,**不列目录**。
        """
        if self.state.get(key) != RUNNING:
            fail(f"{key[0]}/{key[1]} 尚未领取(当前 {self.state.get(key)})")
        notes = self.manifest["note_sha256"]
        return Workspace(key[0], raw, self.library.read(key[1]), budget,
                         note_sha256=notes[key[0]] if notes else None)

    def commit(self, key, outcome, *, reason=None):
        """写唯一终态。提交幂等;冲突提交硬失败。"""
        if key not in self.state:
            fail(f"{key} 不在预期任务清单里")
        if outcome not in FINAL_STATES:
            fail(f"终态非法:{outcome!r}")
        if outcome == "FAIL" and reason not in TECHNICAL_REASONS:
            fail(f"FAIL 必须带技术原因码,收到 {reason!r} —— "
                 "技术失败与模型 Unknown 分开编码")
        if key in self.terminal:
            if self.terminal[key] == outcome:
                return self.terminal[key]          # 幂等重放
            fail(f"{key[0]}/{key[1]} 已是 {self.terminal[key]},"
                 f"不接受冲突提交 {outcome}")
        self.terminal[key] = outcome
        self.state[key] = outcome
        return outcome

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

    def run_manifest(self, *, model, budget, roles, feedback):
        """§4.1 `run_manifest.json`。数据与定义版本从冻结清单来,不由调用方复述。"""
        meta = self.manifest["meta"]
        return {"run_id": self.run_id, "model": model,
                "dataset_version": meta["dataset_version"],
                "split": meta["split"],
                "reference_sha256": meta["reference_sha256"],
                "task_scope": list(self.manifest["scope"]),
                "expected_keys": self.manifest["k"],
                "disabled_keys": len(self.manifest["disabled"]),
                "definition_revisions": self.library.revisions(),
                "budget": dict(budget.caps), "roles": roles,
                "feedback_policy": feedback}
