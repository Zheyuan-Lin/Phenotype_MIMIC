"""scores.json 与 paired.json —— 规范 §4.1 文件接口。

逐例文件、原文、提示、模型回复、映射、参考及未决清单留在受控区;**对外只输出
经审批的汇总**,所以这两份文件里没有 doc_key、patient_key 和任何原句。

两处按审查 2026-12-18 修正:

* **范围与版本只从清单取**,不再接受调用方重新传入的 scope 和可空运行号 ——
  原先可以传入与实际计算不一致的范围。
* **整目录原子发布**。原先顺序覆盖两个文件,第二份若因非有限数值被
  `allow_nan=False` 拒绝,第一份已经更新而第二份还是上一轮的,留下新旧混合。
"""

import json
import os
import pathlib
import shutil
import tempfile

from ..contract import fail
from .manifest import manifest_digest
from .score import unestimable

SPEC = "EvoPheno-v1.0"

#: 资源字段白名单。只收数值,不转发任意嵌套日志 —— 日志里可能有逐例报错内容。
RESOURCE_FIELDS = ("model_requests", "child_requests", "retries", "tool_calls",
                   "input_tokens", "output_tokens", "latency_seconds")


def _resource_change(raw):
    if raw is None:
        return None
    if not isinstance(raw, dict):
        fail("resource_change 必须是对象")
    unknown = sorted(set(raw) - set(RESOURCE_FIELDS))
    if unknown:
        fail(f"resource_change 含白名单之外的字段 {unknown}")
    for name, value in raw.items():
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            fail(f"resource_change.{name} 必须是数值,收到 {value!r}")
        if value != value or value in (float("inf"), float("-inf")):
            fail(f"resource_change.{name} 不是有限数值")
    return dict(raw)


def bind(out, manifest):
    """给手工组装的结果盖上清单摘要,返回新字典。

    `score()` 与 `paired()` 都只看 rows,见不到清单,所以自己拼这两步的调用方
    必须**明说**「这些数出自这份清单」才能出报告 —— 这正是报告端要核的那句话。
    走 `evaluate()` 的不需要它:摘要已经盖好了。
    """
    return {**out, "manifest_digest": manifest_digest(manifest)}


def _binding(manifest, out):
    """版本绑定 —— 报告要能回答"这个数是哪一批、按哪版参考算的"。

    **先核清单摘要再写绑定。** 原先这里只是照抄传入清单的 meta,于是把 A 批的
    数字配 B 批的清单写出去是一份看起来完全正常的报告(审查 2026-12-19)。
    """
    meta = manifest["meta"]
    computed = out.get("manifest_digest")
    actual = manifest_digest(manifest)
    if computed is None:
        fail("结果里没有 manifest_digest —— 请用 scoring.evaluate() 算,"
             "报告不能挂在来源不明的数字上")
    if computed != actual:
        fail(f"这些数不是这份清单算出来的:结果记的是 {computed},"
             f"传入清单是 {actual} —— 换批、换数据版本或换参考快照都会这样")
    return {
        "spec": SPEC,
        "manifest_digest": actual,
        "scoring_version": meta["scoring_version"],
        "dataset_version": meta["dataset_version"],
        "split": meta["split"],
        "reference_sha256": meta["reference_sha256"],
        "baseline_run_id": meta["baseline_run_id"],
        "candidate_run_id": meta["candidate_run_id"],
        "task_scope": list(manifest["scope"]),
        "expected_keys": manifest["k"],          # K 来自清单,不是实收行数
        "received_keys": out["n_keys"],
        "disabled_tasks": len(manifest["disabled"]),
    }


def scores_document(out, manifest):
    """§4.1 `scores.json`。`expected_keys` 是清单的 K,`received_keys` 另列 ——
    两者相等由 reconcile 保证,报告里仍分开写,便于审阅者自己核。"""
    pooled = out["pooled"]
    first = pooled[next(iter(pooled))]
    return {
        **_binding(manifest, out),
        "reference_mask": {"expected_keys": manifest["k"],
                           "valid_references": first["n"],
                           "missing": first["missing"]},
        "patients": out["patients"],
        "by_phenotype": out["by_phenotype"],
        "pooled": pooled,
        "macro_f1": out["macro_f1"],
        "completeness": out.get("completeness"),
        "paired_by_phenotype": out.get("paired_by_phenotype"),
        "support": out.get("support"),
        "unestimable": {
            # `support` 是患者支持度,不是某个运行的指标 —— 跳过它。
            "by_phenotype": {p: {run: unestimable(s) for run, s in runs.items()
                                 if run != "support"}
                             for p, runs in out["by_phenotype"].items()},
            "pooled": {run: unestimable(s) for run, s in pooled.items()},
        },
    }


def paired_document(out, manifest, resource_change=None):
    """§4.1 `paired.json`。"""
    return {
        **_binding(manifest, out),
        "transition": out["transition"],
        **out["paired"],
        # §3.4:资源变化由调用方从 events.jsonl 汇总后传入,评分器不自行推断 ——
        # 不能把更多调用带来的收益直接归因于技能。
        "resource_change": _resource_change(resource_change),
    }


def write_reports(out, manifest, out_dir, resource_change=None):
    """原子发布。两份先全部序列化成功,再整目录换入。"""
    documents = {
        "scores.json": scores_document(out, manifest),
        "paired.json": paired_document(out, manifest, resource_change),
    }
    blobs = {name: json.dumps(doc, ensure_ascii=False, indent=1,
                              allow_nan=False) + "\n"
             for name, doc in documents.items()}          # 任一失败则一份都不写

    out_dir.parent.mkdir(parents=True, exist_ok=True)
    staging = pathlib.Path(tempfile.mkdtemp(prefix=".reports-", dir=out_dir.parent))
    # mkdtemp 建的是 0700,发布目录不该继承它 —— 按 umask 走
    staging.chmod(0o755 & ~_umask())
    aside = None
    try:
        for name, blob in blobs.items():
            (staging / name).write_text(blob, encoding="utf-8")
        # **先把旧版挪开,再把新版改名就位,最后才删旧版。** 原先是先 rmtree
        # 再 rename,中间崩一下就两头皆空 —— 读者既看不到旧的整版也看不到新的
        # (code review 2026-12-19)。
        if out_dir.exists():
            aside = out_dir.with_name(out_dir.name + f".previous-{os.getpid()}")
            shutil.rmtree(aside, ignore_errors=True)
            os.rename(out_dir, aside)
        os.rename(staging, out_dir)
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        if aside is not None and not out_dir.exists():
            os.rename(aside, out_dir)         # 回滚:旧版整版还回去
        raise
    finally:
        if aside is not None and out_dir.exists():
            shutil.rmtree(aside, ignore_errors=True)
    return [out_dir / name for name in sorted(blobs)]


def _umask():
    current = os.umask(0)
    os.umask(current)
    return current
