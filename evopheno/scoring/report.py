"""成本汇总与 metrics.json(docs 02「成本与结果记录」)。

逐例反馈只对 Build 与 Val 发布,且只能在全部预测固定之后;Test 只出汇总(D6)。
"""

import json
import os
import pathlib
import statistics

from ..core import fail

FEEDBACK_SPLITS = ("build", "val", "synthetic")

#: 评分器不依赖 data 模块(只依赖 core),所以仓库根在这里单独取。
_REPO = pathlib.Path(__file__).resolve().parents[2]


def _read_jsonl(path):
    path = pathlib.Path(path)
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


def _pct(values, q):
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, int(q * len(ordered)))] if ordered else None


def cost(run_dir):
    """全部已发生请求都计成本;用量缺失单列比例,不填 0。"""
    events = _read_jsonl(pathlib.Path(run_dir) / "events.jsonl")
    replies = [e for e in events if e["kind"] == "reply"]
    sent = sum(e["kind"] == "sent" for e in events)
    missing = sum(e.get("input_tokens") is None or e.get("output_tokens") is None
                  for e in replies)
    per_task = {}
    for e in replies:
        key = (e["doc_key"], e["phenotype"])
        per_task[key] = per_task.get(key, 0) + (e.get("latency_ms") or 0)
    by_role = {}
    for e in replies:
        by_role[e["role"]] = by_role.get(e["role"], 0) + 1
    return {"requests_sent": sent, "replies": len(replies),
            "no_reply": sent - len(replies),
            "input_tokens": sum(e.get("input_tokens") or 0 for e in replies),
            "output_tokens": sum(e.get("output_tokens") or 0 for e in replies),
            "usage_missing": missing,
            "usage_missing_rate": missing / len(replies) if replies else None,
            "tool_calls": sum(e["kind"] == "tool" for e in events),
            "requests_by_role": by_role,
            "task_latency_ms_median": statistics.median(per_task.values()) if per_task else None,
            "task_latency_ms_p95": _pct(per_task.values(), 0.95),
            "comparable": missing == 0 and sent == len(replies)}


def write(out_path, result, *, split, rows=None):
    """写 <名>.metrics.json;Build/Val 另写同前缀的 <名>.feedback.jsonl(逐例对错)。"""
    if rows is not None and split not in FEEDBACK_SPLITS:
        fail(f"{split} 不发布逐例反馈 —— Test 只出汇总")
    out_path = pathlib.Path(out_path).expanduser().resolve()
    if out_path.parent == _REPO or _REPO in out_path.parents:
        fail(f"{out_path} 在仓库内 —— 评分产物只能写到受控区")
    old = os.umask(0o077)
    try:
        out_path.write_text(json.dumps({"split": split, **result}, ensure_ascii=False,
                                       indent=1, sort_keys=True) + "\n")
        if rows is None:
            return out_path
        # 与 metrics 同名前缀,同一目录下多个模型的逐例反馈不会互相覆盖
        feedback = out_path.with_name(out_path.name.split(".")[0] + ".feedback.jsonl")
        with open(feedback, "w", encoding="utf-8") as fh:
            for r in rows:
                fh.write(json.dumps({k: r[k] for k in r if k != "patient"},
                                    ensure_ascii=False) + "\n")
    finally:
        os.umask(old)
    return out_path
