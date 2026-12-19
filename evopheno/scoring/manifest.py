"""不可变任务清单 —— 评分的唯一分母来源。

审查 2026-12-18 的头号问题:`unify()` 原先只比两侧键集相等,没有独立的预期键集。
**两侧同时漏掉同一行**时全部检查都通过,而结论可以完全反转 —— 实测同一组三条
任务,完整时 ΔF1 = −13.33pp,两侧同漏 d2 时 ΔF1 = +33.33pp。两次都"合法"。

所以 K 不能等于实收行数。它来自受控区的启用任务清单,先锁定,再比对:

    keys(baseline) = keys(candidate) = S

参考值也不从预测里来(原先预测行自带 gold,两侧同时改错或同时置 null 也能通过)。
参考由本清单从受控参考表统一关联,并绑定版本摘要 —— 只比较缺失总数发现不了错位。
"""

import hashlib
import json

from ..contract import (GOLD_VALUES, TASK_STATES, check_split, fail)

#: 清单必须声明的版本绑定。缺一不可 —— 报告要能回答"这个数是哪一批算的"。
REQUIRED_META = ("dataset_version", "split", "reference_sha256",
                 "baseline_run_id", "candidate_run_id", "scoring_version")

#: 两条臂**必须完全相同**的执行指纹。原先 reconcile 只核运行号、分区、键集、
#: 金标掩码、患者归属和原文哈希 —— 定义版本、提示词摘要和模型指纹一个都不核,
#: 于是「定义 v1 的 D」对「定义 v2 的 V0」能顺利出分。§01.1 要求每个运行锁定
#: 模型、模板、定义,§07.1 要求两臂共用同一启用范围与参考快照。
PAIRED_FINGERPRINT = ("definitions_sha256", "prompts_digest", "model_fingerprint")

PREDICTION_FIELDS = ("run_id", "split", "doc_key", "phenotype", "final_state")


def manifest_digest(manifest):
    """清单身份摘要 —— 报告据此确认「这些数就是这份清单算出来的」。

    覆盖分母的全部来源:范围、启用键集、停用键集、K、参考快照与版本绑定。
    换一份清单来写报告,摘要就对不上(审查 2026-12-19:`scores_document(outA,
    manifestB)` 原先会把 B 的数据版本盖在 A 的数字上)。
    """
    meta = manifest["meta"]
    payload = {
        "scope": sorted(manifest["scope"]),
        "keys": sorted("|".join(k) for k in manifest["keys"]),
        "disabled": sorted("|".join(k) for k in manifest["disabled"]),
        "k": manifest["k"],
        "note_sha256": manifest.get("note_sha256"),
        "meta": {k: meta[k] for k in REQUIRED_META},
    }
    blob = json.dumps(payload, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:16]


def _identifier(value, what):
    if not isinstance(value, str) or not value.strip():
        fail(f"{what} 必须是非空字符串,收到 {value!r}")
    return value


def build(*, scope, tasks, patient_of, reference, meta, note_sha256=None):
    """校验并冻结一份任务清单。

    Args:
        scope: 预注册的表型清单。空范围直接拒绝 —— 原先会一路走到除零。
        tasks: [(doc_key, phenotype, task_state)]。只有 ENABLED 进入 S。
        patient_of: doc_key -> patient_key。
        reference: (doc_key, phenotype) -> 0 | 1 | None。**对 S 必须完整覆盖**,
            显式 None(MISSING)合法,缺行硬失败 —— 缺行与显式缺失不是一回事。
        meta: REQUIRED_META 的全部字段。
        note_sha256: doc_key -> 原文 SHA-256。给了就要求每条预测携带并逐条匹配 ——
            上一版把 `note_sha256` 当多余字段拒掉,堵住了洞但无法**核验**版本。
            数据来自 scripts/e01_dataset.py 产出的 raw/MANIFEST.csv。
    """
    scope = tuple(scope)
    if not scope:
        fail("scope 为空。任务范围必须先声明,不能由收到的数据反推。")
    if len(set(scope)) != len(scope):
        fail(f"scope 含重复表型:{scope}")

    missing_meta = [k for k in REQUIRED_META if not meta.get(k)]
    if missing_meta:
        fail(f"清单缺版本绑定字段 {missing_meta}")
    if meta["baseline_run_id"] == meta["candidate_run_id"]:
        fail("两个运行号相同,无法区分原版与候选")
    check_split(meta["split"], allow_fixture=True)

    enabled, disabled = {}, set()
    for doc_key, phenotype, task_state in tasks:
        _identifier(doc_key, "doc_key")
        if task_state not in TASK_STATES:
            fail(f"任务状态非法:{task_state!r},只允许 {list(TASK_STATES)}")
        if phenotype not in scope:
            fail(f"任务 {doc_key}/{phenotype} 落在声明范围之外")
        key = (doc_key, phenotype)
        if key in enabled or key in disabled:
            fail(f"任务清单中 {doc_key}/{phenotype} 重复")
        (disabled.add(key) if task_state == "DISABLED"
         else enabled.__setitem__(key, task_state))
    if not enabled:
        fail("清单里没有任何启用任务")

    owners = {}
    for key in enabled:
        doc_key = key[0]
        if doc_key not in patient_of:
            fail(f"文书 {doc_key} 没有患者映射")
        owners[doc_key] = _identifier(patient_of[doc_key], f"{doc_key} 的 patient_key")

    gold = {}
    for key in enabled:
        if key not in reference:
            fail(f"参考表缺 {key[0]}/{key[1]} 这一行。显式 MISSING 合法,缺行不合法 ——"
                 "两者混用会让漏数伪装成缺参考。")
        value = reference[key]
        if value not in GOLD_VALUES or isinstance(value, bool):
            fail(f"{key[0]}/{key[1]} 的参考值非法:{value!r}")
        gold[key] = value

    notes = None
    if note_sha256 is not None:
        notes = {}
        for doc_key in owners:
            if doc_key not in note_sha256:
                fail(f"文书 {doc_key} 缺原文哈希")
            notes[doc_key] = _identifier(note_sha256[doc_key], f"{doc_key} 的原文哈希")

    empty = sorted({p for p in scope} - {p for _, p in enabled})
    if empty:
        fail(f"声明了表型但清单里没有任何启用任务:{empty}")

    fingerprint = {f: meta.get(f) for f in PAIRED_FINGERPRINT}
    return {"scope": scope, "keys": frozenset(enabled), "disabled": frozenset(disabled),
            "fingerprint": fingerprint,
            "patient_of": dict(owners), "gold": gold, "meta": dict(meta),
            "k": len(enabled), "note_sha256": notes,
            "enabled_per_doc": {d: sum(1 for k in enabled if k[0] == d)
                                for d in owners}}


#: 预测侧**允许看到**的清单字段。白名单而不是黑名单 —— 只剔除 gold 的话,
#: `patient_of` 和 `meta` 还是同一个对象,预测进程既拿得到跨文书的患者关联,
#: 也能反向改评估元数据(审查 2026-12-19)。
PREDICTOR_FIELDS = ("scope", "keys", "disabled", "k", "note_sha256",
                    "enabled_per_doc", "fingerprint")

#: 预测侧可以看到的 meta 子集。参考摘要与运行号是配置,不是答案;
#: 但 split 之外的评估元数据没有理由下发。
PREDICTOR_META = ("dataset_version", "split", "baseline_run_id",
                  "candidate_run_id", "scoring_version", "reference_sha256")


def projection(manifest):
    """给**预测侧**的裁剪投影 —— 白名单 + 深拷贝(§01.2)。

    「传给 Scheduler 的清单必须是裁剪后的投影。不要把含金标的完整 manifest 传入
    后只靠不访问某个键隔离。」所以:金标不在;患者映射不在;其余字段是**副本**,
    改不到评估侧的对象。
    """
    import copy
    trimmed = {k: copy.deepcopy(manifest[k]) for k in PREDICTOR_FIELDS
               if k in manifest}
    meta = manifest.get("meta") or {}
    trimmed["meta"] = {k: meta[k] for k in PREDICTOR_META if k in meta}
    # 调度器要按 doc_key 找正文,但不需要知道那是哪位患者。
    trimmed["patient_of"] = {d: None for d in (manifest.get("patient_of") or {})}
    return trimmed


def from_rows(rows, scope, meta=None):
    """从一张已关联的合表倒推清单 —— **只供夹具与测试使用**。

    夹具自述为"scorer input after key reconciliation",即它本身就是清单已经生效
    之后的状态。生产路径必须走 build(),从受控区的 tasks 与 sealed/reference.csv
    取,**不能从收到的预测反推分母** —— 那正是本文件要防的事。
    """
    base = {"dataset_version": "fixture", "split": "fixture",
            "reference_sha256": "fixture", "baseline_run_id": "fixture-baseline",
            "candidate_run_id": "fixture-candidate", "scoring_version": "fixture"}
    return build(
        scope=scope,
        tasks=[(r["doc_key"], r["phenotype"], "ENABLED") for r in rows],
        patient_of={r["doc_key"]: r["patient_key"] for r in rows},
        reference={(r["doc_key"], r["phenotype"]): r["gold"] for r in rows},
        meta={**base, **(meta or {})})


def predictions_from_rows(rows, which, run_id, split="fixture"):
    """合表的一侧 -> 预测表。预测**不携带 gold** —— 参考只从清单来。"""
    return [{"run_id": run_id, "split": split, "doc_key": r["doc_key"],
             "phenotype": r["phenotype"], "final_state": r[which]} for r in rows]
