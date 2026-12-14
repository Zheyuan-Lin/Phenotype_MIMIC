"""泄漏扫描与物理隔离断言 —— 方案 §4 第 ④ 项。

这些函数的唯一职责是**报错**。它们不修复、不警告、不过滤 —— 方案 §20 要求
生产环境的三次破坏测试「均应报错」,所以这里的每一条都是硬失败。

一个安静地跳过了问题行的流水线,比一个崩掉的流水线危险得多:前者会给出一个
看起来合理的数。
"""

from __future__ import annotations

from collections.abc import Collection, Mapping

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


def assert_t_unexposed(
    t_groups: Collection[str],
    exposed_groups: Collection[str],
    unknown_groups: Collection[str] = (),
) -> None:
    """断言 T 中不含任何已暴露或暴露情况未知的组(方案 §1、§4)。

    ``unknown`` 一律不得进 T —— 方案 §1 明令「不能把无法核对写成没有重叠」。
    """
    exposed_in_t = set(t_groups) & set(exposed_groups)
    if exposed_in_t:
        raise LeakageError(
            f"T 含 {len(exposed_in_t)} 个已暴露组:{sorted(exposed_in_t)[:5]}"
        )
    unknown_in_t = set(t_groups) & set(unknown_groups)
    if unknown_in_t:
        raise LeakageError(
            f"T 含 {len(unknown_in_t)} 个暴露情况未知的组:"
            f"{sorted(unknown_in_t)[:5]}。未知不得进 T。"
        )


def full_scan(
    *,
    patient_keys: Mapping[str, Collection[str]],
    visit_keys: Mapping[str, Collection[str]],
    text_hashes: Mapping[str, Collection[str]],
    duplicate_groups: Mapping[str, Collection[str]],
    t_groups: Collection[str] = (),
    exposed_groups: Collection[str] = (),
    unknown_groups: Collection[str] = (),
) -> dict[str, str]:
    """跑完方案 §4 第 ④ 项的全部四类交集检查,外加 T 与历史的二次比对。

    Returns:
        每项检查的结论。全部通过才返回;任何一项失败都抛 :class:`LeakageError`。
    """
    assert_disjoint(patient_keys, what="患者键")
    assert_disjoint(visit_keys, what="住院键")
    assert_disjoint(text_hashes, what="文本哈希")
    assert_disjoint(duplicate_groups, what="重复组")
    if t_groups:
        assert_t_unexposed(t_groups, exposed_groups, unknown_groups)
    return {
        "patient_keys": "disjoint",
        "visit_keys": "disjoint",
        "text_hashes": "disjoint",
        "duplicate_groups": "disjoint",
        "t_vs_history": "clean" if t_groups else "skipped (T 尚未抽取)",
    }
