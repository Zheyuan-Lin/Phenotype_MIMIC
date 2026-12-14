"""破坏测试 —— 方案 CV2 §20。

> 注入跨组重复、答案字段、非法运算,脚本必须拒绝。

CV2 还加了一条(§19 第 1 步的放行条件):**新脚本不加载过去的预测、阈值或
缓存**。

关键词是**报错**。一个把问题行悄悄过滤掉的检查等于没有检查:它会让流水线
继续跑完,然后给出一个看起来合理的数。所以每一条都断言抛异常。
"""

from __future__ import annotations

import pytest

from cohort_validity.split.assign import (
    N_FOLDS,
    deterministic_order,
    inner_folds,
    outer_folds,
    split_patients,
)
from cohort_validity.split.leakage import (
    LeakageError,
    assert_disjoint,
    assert_fit_region_clean,
    assert_fresh_run,
    assert_group_within_one_fold,
    assert_no_legacy_inputs,
    assert_request_clean,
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
    assert_disjoint({"D0": {"p1", "p2"}, "D1": {"p3"}}, what="患者键")
    with pytest.raises(LeakageError, match="患者键在 D0 与 D1 之间重叠"):
        assert_disjoint({"D0": {"p1", "p2"}, "D1": {"p2", "p3"}}, what="患者键")


def test_identical_text_hash_across_partitions_is_refused():
    with pytest.raises(LeakageError, match="文本哈希"):
        assert_disjoint({"D0": {"h1"}, "D1": {"h1"}}, what="文本哈希")


# ------------------------------- ③ 留出键混入折外阈值拟合

def test_holdout_key_injected_into_threshold_fit_is_refused():
    fit = {"p1", "p2", "p3"}
    holdout = {"p9", "p8"}
    assert_fit_region_clean(fit, holdout)          # 干净时通过

    with pytest.raises(LeakageError, match="混入 1 个留出键"):
        assert_fit_region_clean(fit | {"p9"}, holdout)


def test_holdout_keys_are_never_in_the_fit_region():
    with pytest.raises(LeakageError, match="留出键"):
        assert_fit_region_clean({"p001"}, {"p001"}, region="第 1 折")


def test_every_outer_fold_fits_on_a_disjoint_region():
    split = split_patients([f"p{i:04d}" for i in range(200)], d0_size=80)
    for fold, fit, holdout in outer_folds(split):
        assert_fit_region_clean(fit, holdout, region=f"第 {fold} 折")
        assert set(fit).isdisjoint(holdout)
        assert set(fit) | set(holdout) == set(split.d1)


def test_inner_folds_also_stay_disjoint():
    split = split_patients([f"p{i:04d}" for i in range(200)], d0_size=80)
    _, fit, _ = outer_folds(split)[0]
    for fold, inner_fit, inner_holdout in inner_folds(fit):
        assert_fit_region_clean(inner_fit, inner_holdout, region=f"内层第 {fold} 折")
        assert set(inner_fit) | set(inner_holdout) == set(fit)


# --------------------------------------- ④ 旧产物混入本轮输入

@pytest.mark.parametrize("path", [
    "/Users/x/Desktop/mipa-workspace/experiments/results/predictions.csv",
    "~/mimic-controlled/legacy-copy-2026-12-14/raw/x.csv",
    "/Users/x/MIPA/MIPA/output/scores.csv",
    "reports/_archive_pre_resplit_2026-12-08/ledger.csv",
    "experiments/wave2/thresholds.json",
])
def test_legacy_inputs_are_refused(path):
    with pytest.raises(LeakageError, match="旧项目的路径"):
        assert_no_legacy_inputs([path])


def test_this_round_inputs_pass():
    assert_no_legacy_inputs([
        "/Users/x/mimic-controlled/cv2/raw/discharge.csv.gz",
        "/Users/x/mimic-controlled/cv2/derived/records.csv",
    ])


def test_reusing_a_run_id_is_refused():
    assert_fresh_run("cv2-run-002", {"cv2-run-001"})
    with pytest.raises(LeakageError, match="已存在"):
        assert_fresh_run("cv2-run-001", {"cv2-run-001"})


# --------------------------------------------- 划分本身的确定性

def test_assignment_is_reproducible_and_seed_bound():
    keys = [f"g{i:03d}" for i in range(50)]
    assert deterministic_order(keys, "dev") == deterministic_order(keys, "dev")
    # 四种用途必须互不相关,否则选人、选住院与分折会彼此牵连
    orders = {p: deterministic_order(keys, p) for p in ("person", "visit", "dev", "fold")}
    assert len({tuple(v) for v in orders.values()}) == 4
    # 换盐 = 换分区
    assert deterministic_order(keys, "dev") != deterministic_order(keys, "dev", seed="other")


def test_duplicate_group_keys_are_refused_at_the_door():
    with pytest.raises(ValueError, match="组键必须唯一"):
        deterministic_order(["g1", "g1", "g2"], "dev")


def test_folds_are_balanced_and_every_d1_key_has_exactly_one():
    keys = [f"g{i:04d}" for i in range(180)]
    split = split_patients(keys, d0_size=80)
    assert len(split.d0) == 80
    assert len(split.d1) == 100
    assert set(split.d0).isdisjoint(split.d1)
    assert set(split.fold_sizes()) == {20}


def test_the_protocols_own_arithmetic_reproduces(  # noqa: D401
):
    """方案 §5:若原始 1,011 人全部通过核查,D1 为 931 人,五折 187、186×4。

    这不是示例,是方案写死的分母。算出别的数就说明划分实现与方案不一致。
    """
    split = split_patients([f"p{i:05d}" for i in range(1011)], d0_size=80)
    assert len(split.d0) == 80
    assert len(split.d1) == 931
    assert split.fold_sizes() == (187, 186, 186, 186, 186)
    assert sum(split.fold_sizes()) == 931
    # 每人恰好一次折外结果
    seen = [k for _, _, holdout in outer_folds(split) for k in holdout]
    assert len(seen) == len(set(seen)) == 931


def test_d0_and_d1_are_disjoint_from_each_other_under_the_scan():
    keys = [f"g{i:04d}" for i in range(120)]
    split = split_patients(keys, d0_size=80)
    assert_disjoint({"D0": split.d0, "D1": split.d1}, what="患者键")


def test_too_few_patients_for_d0_is_refused():
    with pytest.raises(ValueError, match="不足以切出 D0"):
        split_patients([f"p{i}" for i in range(50)], d0_size=80)


def test_fold_count_is_five():
    assert N_FOLDS == 5
