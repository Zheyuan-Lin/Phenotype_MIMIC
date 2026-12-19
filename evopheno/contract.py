"""三条状态轴、错误码与任务键 —— 规范 §1.2、§3.1。两个模块共用。

三条轴**必须分列**(§3.1):任务是否启用决定是否发请求,参考是否可用决定是否
能评分,模型输出决定本次预测结果。未请求、参考缺失、标注分歧、模型弃权和明确
阴性不允许共用同一编码。

全部检查抛 DataError,**不用 assert** —— `python -O` 会把断言整个去掉,那样
"检查没跑"会伪装成"检查通过"。
"""

import hashlib

#: 16 个临床表型。`none` 不是第 17 项(§2.1),它是"以上均无"的派生判断。
PHENOTYPES = (
    "alcohol_abuse", "c_diff_complication", "c_diff_past", "dementia",
    "depression", "diabetes_type_1", "diabetes_type_2", "hfpef", "hfref",
    "hypertension", "metastatic_cancer", "obesity", "rheumatoid_arthritis",
    "sle", "vte_complication", "vte_past",
)

#: 本轮**允许运行的分区**。取自 templates/run.json 的 `allowed_splits`。
#:
#: v1.1 §01.1:「首轮关闭⋯对 Val、Test 的访问」;§09:「Val 和 Test 均不在本次
#: 启动计划内」。原先这条只写在模板的 JSON 里,代码一个闸都没有 —— manifest 里
#: 的 split 写错一个字就会静默跑在 Test 上。解锁 val/test 必须先改合同,
#: 所以这里是硬编码常量而不是配置项。
ALLOWED_SPLITS = ("synthetic", "build")

#: 仅供离线夹具与测试。永远不得出现在真实运行里。
FIXTURE_SPLITS = ("fixture",)

TASK_STATES = ("ENABLED", "DISABLED")
REFERENCE_STATES = ("POS", "NEG", "MISSING")
FINAL_STATES = ("POS", "NEG", "UNKNOWN", "FAIL")

#: 终态之前的生命周期状态。评分前仍有这些即拒绝出报告(§1.2),
#: **不得把缺行直接补成 FAIL**。
PENDING_STATES = ("PENDING", "RUNNING")

#: 金标取值。null 表示参考缺失。
GOLD_VALUES = (0, 1, None)

#: 合同类错误码 —— 可返回给 Agent 修正(§2.4 校验次序即此顺序)。
CONTRACT_ERRORS = ("SCHEMA", "MISSING_EVIDENCE", "OUT_OF_VIEW", "BAD_QUOTE",
                   "AMBIGUOUS_QUOTE", "POLICY", "PARTIAL_ABSENCE")

#: 技术类错误码 —— 与模型 Unknown 分开计数(§2.3)。
TECHNICAL_ERRORS = ("TIMEOUT", "CONTEXT_LOSS", "BUDGET")

#: 可以写进终态的全部原因。**调度器与账本共用这一个集合**(审查 2026-12-18)。
#: 原先二者只认技术码,于是"最后一次仍是坏引文"根本出不了表 —— 既不能记成
#: TIMEOUT(那是谎报),也不能记成 UNKNOWN(那是把工程失败说成临床不确定),
#: 更不能删行。合同错误必须能作为终态原因存在,但**不占用 final_state**。
TERMINAL_REASONS = CONTRACT_ERRORS + TECHNICAL_ERRORS

#: 配对转移表的四个类别,行列同序(§3.3)。
CLASSES = ("C", "E", "U", "X")


class DataError(RuntimeError):
    """数据不满足规范要求。一律中止,不降级为警告。"""


def fail(msg):
    raise DataError(msg)


def check_split(split, *, allow_fixture=False):
    """分区闸。真实运行只认 ALLOWED_SPLITS。"""
    allowed = ALLOWED_SPLITS + (FIXTURE_SPLITS if allow_fixture else ())
    if split not in allowed:
        fail(f"分区 {split!r} 本轮不允许运行,只允许 {list(allowed)} —— "
             "Val 与 Test 在首轮关闭(§01.1、§09)。解锁要先改合同,不是改配置。")
    return split


def task_key(row):
    """§1.2:`task_key = (doc_key, phenotype)`。"""
    return row["doc_key"], row["phenotype"]


def classify(final_state, gold):
    """终态 × 金标 -> C / E / U / X(§3.3)。只对有有效金标的键调用。

    C 正确、E 明确答错、U 未决、X 技术失败。**U 与 X 绝不并入 NEG。**

    自行校验而不假定调用方已校验:原先任何未识别状态都会落进"非阳性"比较,
    `classify("MAYBE", 0)` 返回 C(审查 2026-12-18)。
    """
    if final_state not in FINAL_STATES:
        fail(f"终态非法:{final_state!r},只允许 {list(FINAL_STATES)}")
    if gold not in (0, 1) or isinstance(gold, bool):
        fail(f"金标必须是 0 或 1 才能分类,收到 {gold!r} —— 缺参考的键不参与分类")
    if final_state == "UNKNOWN":
        return "U"
    if final_state == "FAIL":
        return "X"
    answered_positive = final_state == "POS"
    return "C" if answered_positive == (gold == 1) else "E"


def rows_digest(rows):
    """这批合表的指纹。

    用来确认 scores、result 和 check_margins 拿到的是**同一批** rows。边际相同
    的不同配对能让真实的 0 纠正 0 改坏变成 1 纠正 1 改坏(审查 2026-12-18),
    光比边际抓不住 —— 审查自己给的办法是"按输入键和值的摘要复查来源"。

    按排序后的键值算,所以与行序无关。
    """
    payload = "\x1f".join(
        f"{r['doc_key']}\x1e{r['phenotype']}\x1e{r['gold']}"
        f"\x1e{r['baseline']}\x1e{r['candidate']}"
        for r in sorted(rows, key=lambda r: (r["doc_key"], r["phenotype"])))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


def ratio(numerator, denominator):
    """分母为零返回 None —— §3.2「零分母返回 null 和原因」,不返回 0。"""
    return None if not denominator else numerator / denominator
