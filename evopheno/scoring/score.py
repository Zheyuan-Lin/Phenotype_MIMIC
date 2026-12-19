"""八格表、三个分母与八个指标 —— 规范 §3.1、§3.2。

三个计数口径(§3.1):K 启用的预期任务数,N 其中有有效二元金标的数,
A 是 N 中给出 POS 或 NEG 的数。K 用于工程完整性与成本,N 用于全量正确率与
覆盖率,A 用于已回答风险。三者必须分别列报,不可互相替代。
"""

import collections

from ..contract import (CONTRACT_ERRORS, PHENOTYPES, TECHNICAL_ERRORS,
                        fail, ratio, rows_digest)   # noqa: F401  PHENOTYPES 供调用方用

#: 八格的固定顺序。行是金标,列是终态(§3.2)。
CELLS = ("tp", "fn", "u1", "x1", "fp", "tn", "u0", "x0")

_CELL = {(1, "POS"): "tp", (1, "NEG"): "fn", (1, "UNKNOWN"): "u1", (1, "FAIL"): "x1",
         (0, "POS"): "fp", (0, "NEG"): "tn", (0, "UNKNOWN"): "u0", (0, "FAIL"): "x0"}


def tally(rows, run):
    """一个表型(或合并后)的八格与派生计数。

    金标为 null 的键只进 `missing`,**不进 N** —— 缺参考保留预测和成本,
    但排除标签指标与学习反馈(§3.1)。
    """
    t = dict.fromkeys(CELLS, 0)
    t["missing"] = 0
    for row in rows:
        if row["gold"] is None:
            t["missing"] += 1
            continue
        t[_CELL[row["gold"], row[run]]] += 1
    t["n"] = sum(t[c] for c in CELLS)
    t["answered"] = t["tp"] + t["tn"] + t["fp"] + t["fn"]
    t["positive"] = t["tp"] + t["fn"] + t["u1"] + t["x1"]
    # FN 只指明确错答阴性;全量阳性检出用 FN*,含义是所有未检出的金标阳性(§3.2)
    t["fn_star"] = t["fn"] + t["u1"] + t["x1"]
    t["correct"] = t["tp"] + t["tn"]
    return t


def metrics(t):
    """八个指标。分母为零一律 None,**不返回 0**(§3.2「零分母」)。

    注意 precision 与 f1 的分母不同:金标无阳性而有误报时 precision = 0.0、
    f1 = 0.0,但 recall 不可估 —— 这三者的分母分别是 tp+fp、2tp+fp+fn*、P。
    """
    unknown = t["u1"] + t["u0"]
    failure = t["x1"] + t["x0"]
    return {
        "precision": ratio(t["tp"], t["tp"] + t["fp"]),
        "recall": ratio(t["tp"], t["positive"]),
        "f1": ratio(2 * t["tp"], 2 * t["tp"] + t["fp"] + t["fn_star"]),
        "accuracy_all": ratio(t["correct"], t["n"]),
        "coverage": ratio(t["answered"], t["n"]),
        "risk": ratio(t["fp"] + t["fn"], t["answered"]),
        "unknown_rate": ratio(unknown, t["n"]),
        "failure_rate": ratio(failure, t["n"]),
    }


#: 每个指标的分母是什么 —— 不可估时据此给出原因(§3.2)。
DENOMINATORS = {
    "precision": ("tp + fp", "没有给出任何阳性预测"),
    "recall": ("P", "参考中没有阳性"),
    "f1": ("2tp + fp + fn*", "预测阳性集合与参考阳性集合均为空"),
    "accuracy_all": ("N", "没有有效参考"),
    "coverage": ("N", "没有有效参考"),
    "risk": ("A", "没有任何明确的二元回答"),
    "unknown_rate": ("N", "没有有效参考"),
    "failure_rate": ("N", "没有有效参考"),
}


def unestimable(s):
    """哪些指标不可估,以及为什么。§3.2 要求返回 null **和原因**。"""
    return {name: {"denominator": DENOMINATORS[name][0],
                   "reason": DENOMINATORS[name][1]}
            for name in DENOMINATORS if s[name] is None}


def patient_support(rows):
    """每个表型的患者数与阳性患者数 —— §3.2「报告每项的患者数、阳性患者数」。

    标签是**小结的属性**不是患者的属性:同一患者的不同住院可以标签相反,所以
    阳/阴患者数之和可以超过患者总数。这两个数只作支持度描述,不可当分母。
    """
    patients = {r["patient_key"] for r in rows}
    positive = {r["patient_key"] for r in rows if r["gold"] == 1}
    negative = {r["patient_key"] for r in rows if r["gold"] == 0}
    return {"patients": len(patients), "positive_patients": len(positive),
            "negative_patients": len(negative),
            "discordant_patients": len(positive & negative)}


def summarise(rows, run):
    """八格 + 派生 + 八指标,合成一份报表。"""
    t = tally(rows, run)
    return {**{c: t[c] for c in CELLS},
            "n": t["n"], "missing": t["missing"], "answered": t["answered"],
            "positive": t["positive"], "fn_star": t["fn_star"],
            **metrics(t), "correct": t["correct"]}


def macro_f1(by_phenotype, scope, run):
    """范围内各表型阳性 F1 的等权平均。

    **任一预定项不可估则整体不可估**,禁止静默删项(§3.2)。先按表型在全部小结
    上各算一次再平均,不得先平均患者、批次或分区。
    """
    values = [by_phenotype[p][run]["f1"] for p in scope]
    if any(v is None for v in values):
        return None
    return sum(values) / len(values)


def score(rows, scope, runs=("baseline", "candidate")):
    """逐表型八格表、合并计数与宏平均。

    `pooled` 是把全部计数相加后再评分,其中 F1 是 **micro-F1**,不是 macro。
    """
    scope = tuple(scope)
    if not scope:
        fail("scope 为空 —— 范围必须先声明")
    if len(set(scope)) != len(scope):
        fail(f"scope 含重复表型 {scope},会改写表型权重")
    stray = sorted({r["phenotype"] for r in rows} - set(scope))
    if stray:
        fail(f"rows 含范围之外的表型 {stray[:5]},会被 pooled 计入")
    by_phenotype = {
        p: {**{run: summarise([r for r in rows if r["phenotype"] == p], run)
               for run in runs},
            "support": patient_support([r for r in rows if r["phenotype"] == p])}
        for p in scope
    }
    for p in scope:
        for run in runs:
            check_identities(by_phenotype[p][run], f"{p}/{run}")
    support = {"all": patient_support(rows)}
    return {
        "rows_digest": rows_digest(rows),
        "n_keys": len(rows),
        "patients": len({r["patient_key"] for r in rows}),
        "by_phenotype": by_phenotype,
        "pooled": {run: summarise(rows, run) for run in runs},
        "support": support,
        "macro_f1": {run: macro_f1(by_phenotype, scope, run) for run in runs},
    }


def check_identities(s, where):
    """§3.2「必须通过的恒等式」。违反即 DataError —— 是实现错误,不是数据问题。"""
    unknown, failure = s["u1"] + s["u0"], s["x1"] + s["x0"]
    if s["n"] != s["answered"] + unknown + failure:
        fail(f"{where}:N = A + U + X 不成立")
    if s["n"] > 0:
        total = s["coverage"] + s["unknown_rate"] + s["failure_rate"]
        if abs(total - 1.0) > 1e-12:
            fail(f"{where}:覆盖率 + 未决率 + 失败率 = {total},应为 1")
    if s["answered"] > 0:
        expect = s["coverage"] * (1 - s["risk"])
        if abs(s["accuracy_all"] - expect) > 1e-12:
            fail(f"{where}:Accuracy_all ≠ Coverage × (1 − Accepted risk)")


# ------------------------------------------------- 最终数据集完整性(§3.3)

def completeness(rows, manifest, run):
    """文书级与患者级完整性 —— 在 K 上统计,不是在 N 上。

    逐任务指标看不出这个差别:同样少答 16 个,集中在 1 份小结与分散到 16 份,
    全部八格指标、宏平均、合并指标、覆盖率完全相同,但答齐 16 项的小结数从
    31/32 变成 16/32(审查 2026-12-18)。交付的是文书级表型数据集,所以这一项
    直接决定产出能不能用于后续分析。

    缺参考**不影响填充率** —— 填充率问的是"模型有没有给出明确标签",
    与参考是否可用无关。
    """
    k = manifest["k"]
    answered_per_doc = collections.Counter()
    unknown_or_fail = collections.Counter()
    terminal = 0
    for row in rows:
        terminal += 1
        if row[run] in ("POS", "NEG"):
            answered_per_doc[row["doc_key"]] += 1
        else:
            unknown_or_fail[row["doc_key"]] += 1

    enabled_per_doc = manifest["enabled_per_doc"]
    # **「全部启用」按冻结范围判,不按本批最大值**。原先用 max(enabled_per_doc)
    # 当分母:两份文书各只启用了不同的一项时,最大值是 1,于是两份都算"答齐"
    # 并报 2/2 完整(审查 2026-12-19)。清单自己有洞时这个口径会虚高。
    full = len(manifest["scope"])
    full_docs = [d for d, n in enabled_per_doc.items() if n == full]
    complete = [d for d in full_docs if answered_per_doc[d] == full]

    owners = manifest["patient_of"]
    incomplete_patients = {owners[d] for d in unknown_or_fail}
    all_patients = {owners[d] for d in enabled_per_doc}

    states = collections.Counter(row[run] for row in rows)
    return {
        "k": k,
        "task_completion_rate": ratio(terminal, k),
        "label_fill_rate": ratio(sum(answered_per_doc.values()), k),
        "unknown_over_k": ratio(states["UNKNOWN"], k),
        "fail_over_k": ratio(states["FAIL"], k),
        "scope_size": full,
        "fully_enabled_notes": len(full_docs),
        "partially_enabled_notes": len(enabled_per_doc) - len(full_docs),
        "complete_notes": len(complete),
        "complete_note_rate": ratio(len(complete), len(full_docs)),
        "incomplete_patients": len(incomplete_patients),
        "incomplete_patient_rate": ratio(len(incomplete_patients), len(all_patients)),
        "missing_labels_per_note": dict(sorted(collections.Counter(
            enabled_per_doc[d] - answered_per_doc[d] for d in enabled_per_doc
        ).items())),
    }


# ------------------------------------- 输出修复 vs 临床收益(§05.2)

#: 结构性失败的口径:终态 FAIL 且原因是合同错误码,不是技术码。
def structural_summary(audit_rows):
    """把输出修复与临床收益分开所需的三项计数。

    §05.2:「若需要区分输出修复与临床收益,另报首次合法提案、结构失败和修复后
    成功数」。不报这三项,两条臂的 F1 差里就混着「谁更会写引文」——实测同一份
    临床判断能因引文写法在 D 上失败、在 V0 上修好。

    D 按设计不能修复,所以 `repaired` 在 D 上恒为 0;两臂的 `structural_rejections`
    才是可比的那一项。
    """
    rows = list(audit_rows)
    total = len(rows)
    first_valid = sum(1 for r in rows if r.get("first_proposal_valid"))
    rejected = sum(1 for r in rows if r.get("structural_rejections"))
    repaired = sum(1 for r in rows if r.get("repaired_after_rejection"))
    format_only = sum(1 for r in rows if r.get("format_repair_succeeded"))
    rejudged = sum(1 for r in rows if r.get("rejudged_after_rejection"))
    contract_fail = sum(1 for r in rows if r["final_state"] == "FAIL"
                        and r.get("stop_reason") in CONTRACT_ERRORS)
    technical_fail = sum(1 for r in rows if r["final_state"] == "FAIL"
                         and r.get("stop_reason") in TECHNICAL_ERRORS)
    codes = collections.Counter(c for r in rows for c in r.get("rejection_codes", ()))
    return {
        "tasks": total,
        "first_proposal_valid": first_valid,
        "first_proposal_valid_rate": ratio(first_valid, total),
        "tasks_with_structural_rejection": rejected,
        "structural_rejection_rate": ratio(rejected, total),
        "repaired_after_rejection": repaired,
        # 改格式与重新判断分开 —— 合起来报会把「换了个答案」说成「修好了格式」
        "format_repair_succeeded": format_only,
        "rejudged_after_rejection": rejudged,
        "repair_rate": ratio(repaired, rejected),
        "terminal_contract_failures": contract_fail,
        "terminal_technical_failures": technical_fail,
        "rejection_codes": dict(sorted(codes.items())),
    }
