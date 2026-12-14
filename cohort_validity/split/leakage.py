"""隔离断言 —— 方案 CV2 §1、§4。

CV2 不再以历史使用经历决定纳入,所以**没有**「T 对历史是否暴露」这类检查。
保留下来的是三件与端点是否冻结无关的事:患者隔离、重复检查、答案字段检查,
外加一条新的 —— 本轮脚本不得加载任何旧产物。

这些函数的唯一职责是**报错**。它们不修复、不警告、不过滤 —— 方案 §20 要求
注入跨组重复、答案字段、非法运算时「脚本必须拒绝」,所以每一条都是硬失败。

一个安静地跳过了问题行的流水线,比一个崩掉的流水线危险得多:前者会给出一个
看起来合理的数。
"""

from __future__ import annotations

from collections.abc import Collection, Iterable, Mapping

#: 请求载荷里绝不允许出现的字段名。方案 §4:推理侧只见随机键、单条正文和
#: 对应定义 —— 看不到患者号、分区、参考答案、旧预测或查询条件。
FORBIDDEN_REQUEST_FIELDS = frozenset(
    {
        "reference", "gold", "gold_label", "label", "answer", "y", "y_true",
        "subject_id", "hadm_id", "patient_id", "note_id", "row_id",
        "split", "fold", "role", "query", "qid", "prediction", "prior_prediction",
        "threshold", "score", "difficulty", "challenging", "is_hard",
    }
)


class LeakageError(AssertionError):
    """检测到跨分区泄漏或隔离被破坏。"""


def assert_disjoint(partitions: Mapping[str, Collection[str]], *, what: str) -> None:
    """断言任意两个分区的交集为空。

    Args:
        partitions: {分区名: 键集合}。
        what: 被检查的是什么键 —— 患者键、住院键、文本哈希还是重复组。
    """
    names = list(partitions)
    for i, a in enumerate(names):
        for b in names[i + 1 :]:
            overlap = set(partitions[a]) & set(partitions[b])
            if overlap:
                sample = sorted(overlap)[:5]
                raise LeakageError(
                    f"{what}在 {a} 与 {b} 之间重叠 {len(overlap)} 个:{sample}"
                    f"{' …' if len(overlap) > 5 else ''}"
                )


def assert_group_within_one_fold(fold_of: Mapping[str, int]) -> None:
    """断言每个重复组只落在一个折里。

    键的形式为 ``组键`` → 折号。若同一组的成员被分到不同折,说明去重与划分
    的顺序弄反了 —— 方案 §4 要求**先**在受控区完成重复排查,**再**划分。
    """
    seen: dict[str, int] = {}
    for key, fold in fold_of.items():
        group = key.split("::", 1)[0]
        if group in seen and seen[group] != fold:
            raise LeakageError(
                f"重复组 {group} 同时出现在折 {seen[group]} 与折 {fold}。"
                "去重必须先于划分。"
            )
        seen[group] = fold


def assert_request_clean(payload: Mapping[str, object]) -> None:
    """断言一个推理请求载荷里没有答案、标识或分区信息。

    这是三次破坏测试的第一条:把任一答案列加入请求,必须报错。
    """
    offending = sorted(set(payload) & FORBIDDEN_REQUEST_FIELDS)
    if offending:
        raise LeakageError(
            f"请求载荷含禁止字段 {offending}。推理侧只能看到随机键、正文和定义。"
        )
    # 嵌套结构里也不许藏
    for v in payload.values():
        if isinstance(v, Mapping):
            assert_request_clean(v)


def assert_fit_region_clean(
    fit_keys: Collection[str], holdout_keys: Collection[str], *, region: str = "折外"
) -> None:
    """断言阈值拟合用的键里没有混进留出区的键。

    这是三次破坏测试的第三条:在折外阈值学习中注入留出键,必须报错。
    """
    intruders = set(fit_keys) & set(holdout_keys)
    if intruders:
        sample = sorted(intruders)[:5]
        raise LeakageError(
            f"{region}拟合区混入 {len(intruders)} 个留出键:{sample}。"
            "阈值只能用训练区的有效参考与分数拟合。"
        )


#: 旧产物的路径特征。方案 §1:新流程不读旧评分、阈值、预测、病例批注或
#: 排除名单;§19 放行条件:新脚本不加载过去的预测、阈值或缓存。
LEGACY_PATH_PATTERNS = (
    "mipa-workspace",
    "legacy-copy",
    "/MIPA/",
    "_archive",
    "wave1",
    "wave2",
    "pre_resplit",
)


def assert_no_legacy_inputs(input_paths: Iterable[str]) -> None:
    """断言本轮的输入清单里没有旧项目的产物。

    方案 §19 第 1 步的放行条件就是这一句:**新脚本不加载过去的预测、阈值
    或缓存**。CV2 的全部结果必须可追溯到本轮请求,一个从旧目录读进来的分数
    会让整张表失去这个性质,而且事后极难发现 —— 它看起来和新算的一模一样。
    """
    offending = [
        path
        for path in input_paths
        if any(pattern in path for pattern in LEGACY_PATH_PATTERNS)
    ]
    if offending:
        raise LeakageError(
            f"输入清单含 {len(offending)} 条指向旧项目的路径:{offending[:3]}。"
            "本轮结果必须全部可追溯到本轮请求,旧缓存一律禁用。"
        )


def assert_fresh_run(run_id: str, existing_run_ids: Collection[str]) -> None:
    """断言这是一个全新的运行编号(方案 §1:全新 run_id 与独立输出目录)。

    覆盖旧运行会让「这个数是哪一版算的」变成无法回答的问题。
    """
    if run_id in existing_run_ids:
        raise LeakageError(
            f"运行编号 {run_id!r} 已存在。不覆盖旧运行 —— 新建批次,"
            "旧的留着供追溯。"
        )


def full_scan(
    *,
    patient_keys: Mapping[str, Collection[str]],
    visit_keys: Mapping[str, Collection[str]],
    text_hashes: Mapping[str, Collection[str]],
    duplicate_groups: Mapping[str, Collection[str]],
    input_paths: Iterable[str] = (),
) -> dict[str, str]:
    """跑完方案 §4「划分前的三项核查」的交集部分,外加输入清单检查。

    方案 §4 第 3 条:按组检查 D0 与 D1、每轮拟合与留出侧的键交集,
    **每项交集均应为零**。

    Returns:
        每项检查的结论。全部通过才返回;任何一项失败都抛 :class:`LeakageError`。
    """
    assert_disjoint(patient_keys, what="患者键")
    assert_disjoint(visit_keys, what="住院键")
    assert_disjoint(text_hashes, what="文本哈希")
    assert_disjoint(duplicate_groups, what="重复组")
    if input_paths:
        assert_no_legacy_inputs(input_paths)
    return {
        "patient_keys": "disjoint",
        "visit_keys": "disjoint",
        "text_hashes": "disjoint",
        "duplicate_groups": "disjoint",
        "legacy_inputs": "none" if input_paths else "skipped (未提供输入清单)",
    }
