"""评分前的键核对 —— 规范 §3「先锁分母,再看结果」。

分母来自 manifest(独立的启用任务清单),**不是收到的行数**。要求:

    keys(baseline) = keys(candidate) = S

只比两侧相等是不够的 —— 两侧同时漏同一行会通过,而结论可以反转(审查 2026-12-18)。
参考值由清单从受控参考表关联,预测行不携带 gold。
"""

from ..contract import FINAL_STATES, PENDING_STATES, fail

PREDICTION_FIELDS = ("run_id", "split", "doc_key", "phenotype", "final_state")

#: 清单带了 note_sha256 时,预测必须多带这一个字段供逐条核验。
VERSIONED_FIELDS = PREDICTION_FIELDS + ("note_sha256",)


def _check_fingerprints(fingerprints, manifest, meta):
    from .manifest import PAIRED_FINGERPRINT
    runs = (meta["baseline_run_id"], meta["candidate_run_id"])
    missing = [r for r in runs if r not in fingerprints]
    if missing:
        fail(f"缺这些运行的执行指纹:{missing} —— 两臂的定义、提示词和模型"
             "必须逐项相同才可比")
    declared = manifest.get("fingerprint") or {}
    for field in PAIRED_FINGERPRINT:
        seen = {r: (fingerprints[r] or {}).get(field) for r in runs}
        if len(set(seen.values())) != 1:
            fail(f"两臂的 {field} 不同:{seen} —— 差异会被当成 Agent 的效果")
        value = next(iter(seen.values()))
        if value is None:
            fail(f"{field} 未填 —— 冻结配置的一部分不能留空")
        if declared.get(field) is not None and declared[field] != value:
            fail(f"{field} 与清单声明不符:清单 {declared[field]!r},"
                 f"运行 {value!r}")


def _keyed(rows, manifest, run, run_id):
    """逐运行建 (doc_key, phenotype) -> 终态,并绑定运行号、分区与启用范围。"""
    out = {}
    for row in rows:
        missing = [f for f in PREDICTION_FIELDS if f not in row]
        if missing:
            fail(f"{run} 行缺字段 {missing}")
        notes = manifest["note_sha256"]
        allowed = VERSIONED_FIELDS if notes is not None else PREDICTION_FIELDS
        stray = sorted(set(row) - set(allowed))
        if stray:
            # gold 与 patient_key 要单独说清楚:它们不是"多余字段",是越权。
            why = {"gold": "参考只能由受控参考表关联 —— 预测自带参考等于让被评者提供答案",
                   "patient_key": "预测端不得知道患者身份 —— 只有评分器可以关联患者"}
            note = "；".join(why[f] for f in stray if f in why)
            fail(f"{run} 的预测行含不该有的字段 {stray}" + (f"。{note}" if note else ""))
        key = (row["doc_key"], row["phenotype"])
        if row["run_id"] != run_id:
            fail(f"{run} 混入了运行号 {row['run_id']!r},清单声明的是 {run_id!r}")
        if row["split"] != manifest["meta"]["split"]:
            fail(f"{run} 的 {key[0]}/{key[1]} 分区为 {row['split']!r},"
                 f"清单声明的是 {manifest['meta']['split']!r}")
        if key in out:
            fail(f"{run} 存在重复键 {key[0]}/{key[1]}")
        if key in manifest["disabled"]:
            fail(f"{run} 的 {key[0]}/{key[1]} 是 DISABLED 任务,不应发请求也不应评分")
        if key not in manifest["keys"]:
            fail(f"{run} 的 {key[0]}/{key[1]} 不在启用任务清单里")
        if row["final_state"] in PENDING_STATES:
            fail(f"{run} 的 {key[0]}/{key[1]} 仍为 {row['final_state']},"
                 "评分前必须全部终结 —— 不得把缺行补成 FAIL")
        if row["final_state"] not in FINAL_STATES:
            fail(f"{run} 的 {key[0]}/{key[1]} 终态非法:{row['final_state']!r},"
                 f"只允许 {list(FINAL_STATES)}")
        if notes is not None:
            if "note_sha256" not in row:
                fail(f"{run} 的 {key[0]}/{key[1]} 缺 note_sha256,清单要求核验原文版本")
            if row["note_sha256"] != notes[key[0]]:
                fail(f"{run} 的 {key[0]} 原文哈希与清单不符 —— 两个运行读的不是同一版正文")
        out[key] = row["final_state"]

    expected = manifest["keys"]
    if set(out) != expected:
        short, extra = sorted(expected - set(out)), sorted(set(out) - expected)
        fail(f"{run} 与清单不符:缺 {len(short)} 个 {short[:3]},"
             f"多 {len(extra)} 个 {extra[:3]}(K = {manifest['k']})")
    return out


def unify(baseline, candidate, manifest, *, fingerprints=None):
    """两份预测 + 清单 -> 一张合表,或 DataError。

    参考值取自清单,所以"两侧同时改标"在这里不可能发生 —— 两侧根本不提供参考。

    Args:
        fingerprints: `{run_id: {definitions_sha256, prompts_digest,
            model_fingerprint}}`,取自两份 run_manifest。给了就**逐项要求相同**
            并与清单声明的一致 —— 定义版本、提示词或模型不同的两条臂不可比,
            而原先这三项一个都不核(§01.1、§07.1)。
    """
    meta = manifest["meta"]
    if fingerprints is not None:
        _check_fingerprints(fingerprints, manifest, meta)
    base = _keyed(baseline, manifest, "baseline", meta["baseline_run_id"])
    cand = _keyed(candidate, manifest, "candidate", meta["candidate_run_id"])

    rows = []
    for key in sorted(manifest["keys"]):
        rows.append({"patient_key": manifest["patient_of"][key[0]],
                     "doc_key": key[0], "phenotype": key[1],
                     "gold": manifest["gold"][key],
                     "baseline": base[key], "candidate": cand[key]})
    return rows
