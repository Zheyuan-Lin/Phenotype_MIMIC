"""患者分组与五折内部验证 —— 方案 CV2 §5。

全部随机化都是对 ``SHA-256(seed ∥ purpose ∥ group_key)`` 排序的结果,哈希相同
时按组键决胜。没有随机数发生器,也没有可变状态 —— 同一批键、同一个种子,在
任何机器上给出同一个分区。

CV2 取消了新患者、试标与独立测试分区。全部合格患者只分两段:

* **D0** 80 人 —— 开发提示、查原文映射、验证输出,其中 24 人做工程试跑。
  **不计入主分析。**
* **D1** 其余全部 —— 按患者分五折,每次四折拟合、一折给出留出预测,五轮结束
  后拼回全表,**每人恰好一次折外结果**。

键映射在受控区固定,**不可反复换盐**。换盐等于重划分,而重划分会作废此前测得
的每一个数。
"""

from __future__ import annotations

import hashlib
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from typing import Literal

#: 方案 §5 明文指定的种子。CV2 沿用 CV1 的盐 —— 换盐就是重划分。
SEED = "CV1-20261214"

#: 四种用途各自独立排序,互不相关。
Purpose = Literal["person", "visit", "dev", "fold"]
PURPOSES: tuple[Purpose, ...] = ("person", "visit", "dev", "fold")

#: 单元分隔符。用它而不是常见标点,是为了让组键里出现任何字符都不会改变切分。
UNIT_SEP = "\x1f"

D0_SIZE = 80       #: 开发池前 80 人进 D0
PILOT_SIZE = 24    #: D0 中做工程试跑的人数(方案 §11:每个长度四分位 6 人)
N_FOLDS = 5
N_INNER_FOLDS = 4  #: 内层:当前四个训练折内轮流留一折


def order_key(group_key: str, purpose: Purpose, seed: str = SEED) -> tuple[str, str]:
    """返回 (哈希十六进制, 组键) —— 直接作为排序键使用。"""
    if purpose not in PURPOSES:
        raise ValueError(f"未知用途 {purpose!r},可选 {PURPOSES}")
    payload = UNIT_SEP.join((seed, purpose, group_key)).encode("utf-8")
    return hashlib.sha256(payload).hexdigest(), group_key


def deterministic_order(
    group_keys: Iterable[str], purpose: Purpose, seed: str = SEED
) -> list[str]:
    """按该用途的哈希序排列组键。"""
    keys = list(group_keys)
    if len(set(keys)) != len(keys):
        dupes = sorted({k for k in keys if keys.count(k) > 1})
        raise ValueError(f"组键必须唯一,重复的有 {dupes[:5]}")
    return [k for _, k in sorted(order_key(k, purpose, seed) for k in keys)]


def pick_one_person(
    patients_by_group: Mapping[str, Sequence[str]], seed: str = SEED
) -> dict[str, str]:
    """同一重复组内先按 ``person`` 哈希选一人(方案 §5 固定映射第一步)。

    重复组可能跨患者 —— 完全复制或确认的近重复把两位患者连在一起时,只能留
    一位,否则同一份正文会在样本里出现两次。
    """
    return {
        group: deterministic_order(patients, "person", seed)[0]
        for group, patients in patients_by_group.items()
        if patients
    }


def pick_one_visit(
    visits_by_patient: Mapping[str, Sequence[str]], seed: str = SEED
) -> dict[str, str]:
    """每位患者按 ``visit`` 哈希选一次合格住院(方案 §3、§5)。

    **不得根据模型表现或疾病分布选择入院记录**(§3 第 3 条)。等概率抽样的
    可重建实现就是取哈希序第一条。
    """
    return {
        patient: deterministic_order(visits, "visit", seed)[0]
        for patient, visits in visits_by_patient.items()
        if visits
    }


@dataclass(frozen=True)
class Split:
    """CV2 的全部分区:D0 与分了五折的 D1。"""

    d0: tuple[str, ...]
    d1: tuple[str, ...]
    folds: Mapping[str, int]

    def fold_of(self, group_key: str) -> int:
        return self.folds[group_key]

    def fold_members(self, fold: int) -> tuple[str, ...]:
        return tuple(k for k in self.d1 if self.folds[k] == fold)

    def fold_sizes(self) -> tuple[int, ...]:
        return tuple(len(self.fold_members(f)) for f in range(N_FOLDS))


def split_patients(
    group_keys: Iterable[str], *, d0_size: int = D0_SIZE, seed: str = SEED
) -> Split:
    """把合格患者切成 D0 与五折的 D1。

    方案 §5:开发池按 ``dev`` 哈希排序,前 80 人进入 D0;剩余按 ``fold`` 哈希
    排序,**从 0 计数模 5**。

    若原始 1,011 人全部通过核查,D1 为 931 人,五折为 187、186、186、186、186
    —— ``i % 5`` 在 931 个键上正好给出这个分布。
    """
    ordered = deterministic_order(group_keys, "dev", seed)
    if d0_size > len(ordered):
        raise ValueError(
            f"合格患者只有 {len(ordered)} 人,不足以切出 D0={d0_size}。"
            "D0 是工程与提示开发的前提,不能缩减到看不出接口问题的规模。"
        )
    d0 = tuple(ordered[:d0_size])
    d1 = tuple(deterministic_order(ordered[d0_size:], "fold", seed))
    return Split(d0=d0, d1=d1, folds={k: i % N_FOLDS for i, k in enumerate(d1)})


def engineering_pilot(
    lengths_by_patient: Mapping[str, int],
    *,
    per_quartile: int = PILOT_SIZE // 4,
    seed: str = SEED,
) -> tuple[str, ...]:
    """从 D0 取 24 人做工程试跑:每个长度四分位 6 人,**含最长记录**。

    方案 §11 的验收要求覆盖长度分布的两端 —— 截断和上下文超限只在最长的那些
    记录上才暴露出来,随机取 24 人大概率一个都碰不到。

    Args:
        lengths_by_patient: D0 内每人所选记录的字符数。
    """
    if not lengths_by_patient:
        return ()
    ranked = sorted(lengths_by_patient, key=lambda k: (lengths_by_patient[k], k))
    n = len(ranked)
    picked: list[str] = []
    for q in range(4):
        lo, hi = (n * q) // 4, (n * (q + 1)) // 4
        bucket = ranked[lo:hi]
        picked.extend(deterministic_order(bucket, "dev", seed)[:per_quartile])

    longest = ranked[-1]
    if longest not in picked:
        picked = picked[:-1] + [longest]
    return tuple(dict.fromkeys(picked))


def outer_folds(split: Split) -> list[tuple[int, tuple[str, ...], tuple[str, ...]]]:
    """五轮外层:``(折号, 拟合键, 留出键)``。

    方案 §5:仅在其余四折找最小误差阈值,应用到留出折;重复五轮,每人恰好有
    一次留出结果。
    """
    out = []
    for f in range(N_FOLDS):
        holdout = split.fold_members(f)
        fit = tuple(k for k in split.d1 if split.folds[k] != f)
        out.append((f, fit, holdout))
    return out


def inner_folds(
    fit_keys: Sequence[str], *, n_inner: int = N_INNER_FOLDS, seed: str = SEED
) -> list[tuple[int, tuple[str, ...], tuple[str, ...]]]:
    """外层训练区内的四折,用于选模型、选方法或拟合质量预测器(方案 §5 内层)。

    只有在**需要做选择**时才用。单纯拟合一个阈值不需要内层 —— 内层存在的
    理由是让"选哪个方案"这件事也不碰留出折。
    """
    ordered = deterministic_order(fit_keys, "fold", seed)
    assignment = {k: i % n_inner for i, k in enumerate(ordered)}
    out = []
    for f in range(n_inner):
        holdout = tuple(k for k in ordered if assignment[k] == f)
        fit = tuple(k for k in ordered if assignment[k] != f)
        out.append((f, fit, holdout))
    return out


def split_manifest(split: Split, seed: str = SEED) -> dict[str, object]:
    """分区清单 —— 写入 ``templates/split.csv``,摘要在「重建前」那道锁登记。

    只含组键与角色,不含任何文本、标签或分数。
    """
    rows: list[dict[str, object]] = [
        {"group_key": k, "role": "D0", "fold": None} for k in split.d0
    ]
    rows += [
        {"group_key": k, "role": "D1", "fold": split.fold_of(k)} for k in split.d1
    ]
    payload = UNIT_SEP.join(f"{r['group_key']}={r['role']}:{r['fold']}" for r in rows)
    return {
        "seed": seed,
        "n_d0": len(split.d0),
        "n_d1": len(split.d1),
        "fold_sizes": split.fold_sizes(),
        "rows": rows,
        "manifest_sha256": hashlib.sha256(payload.encode("utf-8")).hexdigest(),
    }
