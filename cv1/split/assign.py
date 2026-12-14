"""可重建的分区与抽样 —— 方案 §5。

全部随机化都是对 ``SHA-256(seed ∥ purpose ∥ group_key)`` 排序的结果,哈希相同
时按组键决胜。没有随机数发生器,也没有可变状态 —— 同一批键、同一个种子,
在任何机器上给出同一个分区。

键映射在受控区固定,**不可反复换盐**。换盐等于重划分,而重划分会作废此前测得
的每一个数。
"""

from __future__ import annotations

import hashlib
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Literal

#: 本研究的固定种子(方案 §5)。
SEED = "CV1-20261214"

#: 四种用途各自独立排序,互不相关。
Purpose = Literal["visit", "dev", "fresh", "fold"]
PURPOSES: tuple[Purpose, ...] = ("visit", "dev", "fresh", "fold")

#: 单元分隔符。用它而不是常见标点,是为了让组键里出现任何字符都不会改变切分。
UNIT_SEP = "\x1f"

D0_SIZE = 80  #: 旧标注中取 80 人做 Prompt 开发与工程测试
PILOT_SIZE = 60  #: 新患者中取 60 人做试标(B)
N_FOLDS = 5


def order_key(group_key: str, purpose: Purpose, seed: str = SEED) -> tuple[str, str]:
    """返回 (哈希十六进制, 组键) —— 直接作为排序键使用。

    组键是**患者或重复组**的标识,不是住院号。方案 §4:同患者、完全复制及经
    确认的近重复连成组,整组一起走,否则重复内容会跨分区。
    """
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


def pick_one_visit(
    visits_by_patient: dict[str, Sequence[str]], seed: str = SEED
) -> dict[str, str]:
    """每位患者从其合格住院中等概率选一次(方案 §3)。

    用 ``visit`` 用途的哈希序取第一条 —— 等价于等概率抽样,且可重建。
    入选**不使用**诊断码、疾病词、模型分数或易读程度。
    """
    return {
        patient: deterministic_order(visits, "visit", seed)[0]
        for patient, visits in visits_by_patient.items()
        if visits
    }


@dataclass(frozen=True)
class DevelopmentSplit:
    """开发侧分区。"""

    d0: tuple[str, ...]
    d1: tuple[str, ...]
    folds: dict[str, int]

    def fold_of(self, group_key: str) -> int:
        return self.folds[group_key]


def split_development(
    group_keys: Iterable[str], *, d0_size: int = D0_SIZE, seed: str = SEED
) -> DevelopmentSplit:
    """从已暴露的开发侧患者中切出 D0 与 D1,并给 D1 分五折。

    方案 §5:按 ``dev`` 序取 D0;余下 D1 按 ``fold`` 序重新排序后,序号从 0 起
    模 5。D0 **永久不参加**正式性能估计。
    """
    ordered = deterministic_order(group_keys, "dev", seed)
    d0 = tuple(ordered[:d0_size])
    d1_keys = ordered[d0_size:]

    d1_ordered = deterministic_order(d1_keys, "fold", seed)
    folds = {k: i % N_FOLDS for i, k in enumerate(d1_ordered)}
    return DevelopmentSplit(d0=d0, d1=tuple(d1_ordered), folds=folds)


@dataclass(frozen=True)
class FreshSplit:
    """新患者分区。``t`` 在锁 2 之前只登记标识,不得查支持度后重抽。"""

    pilot: tuple[str, ...]
    t: tuple[str, ...]
    backup: tuple[str, ...]


def split_fresh(
    group_keys: Iterable[str],
    *,
    t_size: int,
    pilot_size: int = PILOT_SIZE,
    seed: str = SEED,
) -> FreshSplit:
    """按 ``fresh`` 序切出 B、T 与后备池。

    ``t_size`` 由方案 §8 的精度与预算算例在**抽取之前**签署确定,不得按已看到
    的效果追加病例。后备池存在的意义是替换无效标注的整位患者,而不是逐例补齐
    —— 方案 §5 明令「无效标注不得用后备患者逐例补齐」。
    """
    if t_size < 0:
        raise ValueError("t_size 不能为负")
    ordered = deterministic_order(group_keys, "fresh", seed)
    pilot = tuple(ordered[:pilot_size])
    rest = ordered[pilot_size:]
    if t_size > len(rest):
        raise ValueError(
            f"可用未暴露组只有 {len(rest)} 个(已扣除 {pilot_size} 个试标组),"
            f"不足以抽取 T={t_size}。缩减 T 或扩大抽样框,不要动试标组。"
        )
    return FreshSplit(pilot=pilot, t=tuple(rest[:t_size]), backup=tuple(rest[t_size:]))


def split_manifest(
    development: DevelopmentSplit, fresh: FreshSplit, seed: str = SEED
) -> dict[str, object]:
    """分区清单 —— 写入 ``templates/split.csv`` 并在锁 1 签署。

    只含组键与角色,不含任何文本、标签或分数。
    """
    rows: list[dict[str, object]] = []
    for k in development.d0:
        rows.append({"group_key": k, "role": "D0", "fold": None})
    for k in development.d1:
        rows.append({"group_key": k, "role": "D1", "fold": development.fold_of(k)})
    for k in fresh.pilot:
        rows.append({"group_key": k, "role": "B", "fold": None})
    for k in fresh.t:
        rows.append({"group_key": k, "role": "T", "fold": None})
    for k in fresh.backup:
        rows.append({"group_key": k, "role": "backup", "fold": None})

    payload = UNIT_SEP.join(f"{r['group_key']}={r['role']}:{r['fold']}" for r in rows)
    return {
        "seed": seed,
        "n_groups": len(rows),
        "rows": rows,
        "manifest_sha256": hashlib.sha256(payload.encode("utf-8")).hexdigest(),
    }
