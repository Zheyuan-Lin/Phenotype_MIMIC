"""4 × 4 转移表与配对量 —— 规范 §3.3「风险、纠错和完整性要一起看」。

拒答陷阱:把一个 FP 改成 UNKNOWN,F1 从 2/3 升到 1、风险从 1/4 降到 0,
但两个版本都只答对了 3 个 —— **纠正数是 0**。所以 F1 变化必须和转移表、
覆盖、正确总数一起看,不能单独宣称净纠错。
"""

from ..contract import CLASSES, classify, ratio, rows_digest


def transition(rows, baseline="baseline", candidate="candidate"):
    """4 × 4 转移表。**行是基线、列是候选**,行列同为 C/E/U/X。

    只在共同 N 上统计 —— 金标为 null 的键没有对错可言。
    """
    index = {c: i for i, c in enumerate(CLASSES)}
    matrix = [[0] * len(CLASSES) for _ in CLASSES]
    for row in rows:
        if row["gold"] is None:
            continue
        b = classify(row[baseline], row["gold"])
        c = classify(row[candidate], row["gold"])
        matrix[index[b]][index[c]] += 1
    return matrix


def by_phenotype(rows, scope, baseline="baseline", candidate="candidate"):
    """逐表型的转移表与配对量。

    合并的转移表会把一个表型的纠正和另一个表型的改坏抵消掉,看起来没有变化。
    逐表型默认是**探索性**的(§3.5 第 4 条),所以这里只出计数,不做推断。
    """
    out = {}
    for phenotype in scope:
        subset = [r for r in rows if r["phenotype"] == phenotype]
        m = transition(subset, baseline, candidate)
        i = {c: k for k, c in enumerate(CLASSES)}
        at = lambda a, b: m[i[a]][i[b]]                              # noqa: E731
        n = sum(sum(r) for r in m)
        fixes, harms = at("E", "C"), at("C", "E")
        net_all = (fixes + at("U", "C") + at("X", "C")
                   - harms - at("C", "U") - at("C", "X"))
        out[phenotype] = {
            "transition": {"order": list(CLASSES),
                           "rows_baseline_columns_candidate": m},
            "n": n, "fixes": fixes, "harms": harms,
            "net_binary": fixes - harms, "net_all": net_all,
            "net_per_1000": ratio(1000 * net_all, n),
            "error_to_abstain": at("E", "U") + at("E", "X"),
            "abstain_to_error": at("U", "E") + at("X", "E"),
            "correct_to_abstain": at("C", "U") + at("C", "X"),
        }
    return out


def paired(rows, scores, baseline="baseline", candidate="candidate"):
    """纠正、改坏、净增与共同回答风险。

    E 转 U 或 X **不算纠正** —— 少答一个错误不是答对一个。净二元纠错只看
    E↔C,全量正确净增才把 U、X 的出入算进来。
    """
    m = transition(rows, baseline, candidate)
    i = {c: k for k, c in enumerate(CLASSES)}
    at = lambda a, b: m[i[a]][i[b]]

    fixes, harms = at("E", "C"), at("C", "E")
    net_all = (fixes + at("U", "C") + at("X", "C")
               - harms - at("C", "U") - at("C", "X"))
    joint = at("C", "C") + at("C", "E") + at("E", "C") + at("E", "E")
    n = scores["pooled"][baseline]["n"]

    macro_b = scores["macro_f1"][baseline]
    macro_c = scores["macro_f1"][candidate]
    delta = None if macro_b is None or macro_c is None else 100 * (macro_c - macro_b)

    return {
        "rows_digest": rows_digest(rows),
        "transition": {"order": list(CLASSES), "rows_baseline_columns_candidate": m},
        "paired": {
            "fixes": fixes,
            "harms": harms,
            "net_binary": fixes - harms,
            "net_all": net_all,
            "net_per_1000": ratio(1000 * net_all, n),
            "delta_macro_f1_pp": delta,
            "joint_answered": joint,
            "joint_risk_baseline": ratio(at("E", "C") + at("E", "E"), joint),
            "joint_risk_candidate": ratio(at("C", "E") + at("E", "E"), joint),
            # 审查要求单列这三类流向:它们都不是纠正,但会抬高阳性集合 F1。
            "error_to_abstain": at("E", "U") + at("E", "X"),
            "abstain_to_error": at("U", "E") + at("X", "E"),
            "correct_to_abstain": at("C", "U") + at("C", "X"),
            # 两个改善标志分列:二元纠错只看 E↔C,全量净增把 U、X 的出入也算进来。
            # 它们可以反号 —— 把一个错答改成弃权时 net_binary 升、net_all 降。
            # 这两个是**事实陈述**,不是版本选择策略;门槛留给实验配置。
            "binary_net_improved": fixes - harms > 0,
            "overall_net_improved": net_all > 0,
        },
    }


def check_margins(rows, scores, result, baseline="baseline", candidate="candidate"):
    """转移表必须由**这批 rows** 重建得到,边际必须还原八格计数(§3.3),
    且 `net_all` 必须等于候选正确数减基线正确数。

    原先 `rows` 参数没被用上,边际相同但配对不同的表能蒙混过关(审查 2026-12-18)。
    现在先逐键重建再比对,跨批复用 scores/result 会在这里被抓住。
    """
    from ..contract import fail
    digest = rows_digest(rows)
    for name, blob in (("scores", scores), ("result", result)):
        if blob.get("rows_digest") != digest:
            fail(f"{name} 的 rows_digest 为 {blob.get('rows_digest')!r},本批 rows 是 "
                 f"{digest!r} —— 它来自另一批数据。边际相同的不同配对光比边际抓不住。")
    m = result["transition"]["rows_baseline_columns_candidate"]
    if m != transition(rows, baseline, candidate):
        fail("转移表与本批 rows 重建的结果不符")
    for axis, run in ((0, baseline), (1, candidate)):
        marg = ([sum(r) for r in m] if axis == 0
                else [sum(r[j] for r in m) for j in range(len(CLASSES))])
        s = scores["pooled"][run]
        want = [s["correct"], s["fp"] + s["fn"], s["u1"] + s["u0"], s["x1"] + s["x0"]]
        if marg != want:
            fail(f"{run} 侧转移表边际 {marg} 与八格 {want} 不符")
    delta_correct = (scores["pooled"][candidate]["correct"]
                     - scores["pooled"][baseline]["correct"])
    if result["paired"]["net_all"] != delta_correct:
        fail(f"net_all = {result['paired']['net_all']},但候选正确数减基线为 "
             f"{delta_correct}")
