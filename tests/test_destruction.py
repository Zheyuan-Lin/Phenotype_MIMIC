"""三次破坏测试 —— 方案 §20。

> 将任一答案列加入请求、移动重复病历至另一折、在折外阈值学习中注入留出键,
> 均应报错。

关键词是**报错**。一个把问题行悄悄过滤掉的检查等于没有检查:它会让流水线
继续跑完,然后给出一个看起来合理的数。所以每一条都断言抛异常。
"""

from __future__ import annotations

import pytest

from cv1.split.assign import deterministic_order, split_development
from cv1.split.leakage import (
    LeakageError,
    assert_disjoint,
    assert_fit_region_clean,
    assert_group_within_one_fold,
    assert_request_clean,
    assert_t_unexposed,
)

pytestmark = pytest.mark.destruction


# ------------------------------------------------- ① 答案列注入请求载荷

def test_clean_request_passes():
    assert_request_clean(
        {
            "request_key": "9f2a1c",
            "prompt_version": "P0",
            "definition": "Hypertension: ...",
            "note_json": '"Discharge summary ..."',
        }
    )


@pytest.mark.parametrize(
    "field",
    ["reference", "gold", "gold_label", "label", "answer", "y_true",
     "subject_id", "hadm_id", "note_id", "split", "fold", "qid",
     "prediction", "threshold", "score", "challenging"],
)
def test_any_answer_or_identifier_field_is_refused(field):
    payload = {"request_key": "9f2a1c", "note_json": '"x"', field: 1}
    with pytest.raises(LeakageError, match="禁止字段"):
        assert_request_clean(payload)


def test_answer_hidden_in_a_nested_object_is_also_refused():
    payload = {
        "request_key": "9f2a1c",
        "note_json": '"x"',
        "meta": {"provenance": "p0", "gold_label": 1},
    }
    with pytest.raises(LeakageError, match="禁止字段"):
        assert_request_clean(payload)


# --------------------------------------- ② 重复病历被移到另一折

def test_duplicate_group_spanning_two_folds_is_refused():
    fold_of = {
        "g001::visit_a": 0,
        "g001::visit_b": 0,
        "g002::visit_a": 1,
    }
    assert_group_within_one_fold(fold_of)   # 一致时通过

    fold_of["g001::visit_b"] = 3            # 把同组的另一条挪走
    with pytest.raises(LeakageError, match="重复组 g001"):
        assert_group_within_one_fold(fold_of)


def test_same_patient_in_two_partitions_is_refused():
    assert_disjoint({"D1": {"p1", "p2"}, "T": {"p3"}}, what="患者键")
    with pytest.raises(LeakageError, match="患者键在 D1 与 T 之间重叠"):
        assert_disjoint({"D1": {"p1", "p2"}, "T": {"p2", "p3"}}, what="患者键")


def test_identical_text_hash_across_partitions_is_refused():
    with pytest.raises(LeakageError, match="文本哈希"):
        assert_disjoint({"B": {"h1"}, "T": {"h1"}}, what="文本哈希")


# ------------------------------- ③ 留出键混入折外阈值拟合

def test_holdout_key_injected_into_threshold_fit_is_refused():
    fit = {"p1", "p2", "p3"}
    holdout = {"p9", "p8"}
    assert_fit_region_clean(fit, holdout)          # 干净时通过

    with pytest.raises(LeakageError, match="混入 1 个留出键"):
        assert_fit_region_clean(fit | {"p9"}, holdout)


def test_t_keys_are_never_in_the_fit_region():
    with pytest.raises(LeakageError, match="留出键"):
        assert_fit_region_clean({"t001"}, {"t001"}, region="T")


# --------------------------------------------- T 的暴露与未知

def test_exposed_or_unknown_patient_in_t_is_refused():
    assert_t_unexposed({"n1", "n2"}, exposed_groups={"o1"}, unknown_groups={"u1"})

    with pytest.raises(LeakageError, match="已暴露组"):
        assert_t_unexposed({"n1", "o1"}, exposed_groups={"o1"})

    with pytest.raises(LeakageError, match="未知不得进 T"):
        assert_t_unexposed({"n1", "u1"}, exposed_groups=set(), unknown_groups={"u1"})


# --------------------------------------------- 划分本身的确定性

def test_assignment_is_reproducible_and_seed_bound():
    keys = [f"g{i:03d}" for i in range(50)]
    assert deterministic_order(keys, "dev") == deterministic_order(keys, "dev")
    # 不同用途必须给出不同的序,否则 dev 与 fresh 会相关
    assert deterministic_order(keys, "dev") != deterministic_order(keys, "fresh")
    # 换盐 = 换分区
    assert deterministic_order(keys, "dev") != deterministic_order(keys, "dev", seed="other")


def test_duplicate_group_keys_are_refused_at_the_door():
    with pytest.raises(ValueError, match="组键必须唯一"):
        deterministic_order(["g1", "g1", "g2"], "dev")


def test_folds_are_balanced_and_every_d1_key_has_exactly_one():
    keys = [f"g{i:04d}" for i in range(180)]
    split = split_development(keys, d0_size=80)
    assert len(split.d0) == 80
    assert len(split.d1) == 100
    assert set(split.d0).isdisjoint(split.d1)
    counts = {f: sum(1 for k in split.d1 if split.fold_of(k) == f) for f in range(5)}
    assert set(counts.values()) == {20}


def test_d0_and_d1_are_disjoint_from_each_other_under_the_scan():
    keys = [f"g{i:04d}" for i in range(120)]
    split = split_development(keys, d0_size=80)
    assert_disjoint({"D0": split.d0, "D1": split.d1}, what="患者键")
