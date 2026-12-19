"""评分器验收 —— 由 docs/EvoPheno_Scoring_Fixtures_v1.json 驱动。

夹具是合同:整数与 null 精确比较,浮点绝对误差不得超过 1e−10(规范 §4.2)。
测试不复述期望值 —— 任何硬编码的数字都会让夹具失去唯一事实源的地位。
"""

import json
import random

import pytest

import fixture_path

from evopheno import (DataError, evaluate, from_rows, predictions_from_rows,
                      score, unify)

#: 夹具先找 docs/,再找 tests/fixtures/。`docs/` 已被 .gitignore 排除,所以
#: 干净克隆上这里会落空 —— 那时整个文件跳过,而不是在收集阶段就崩。
#: 要让这 22 项在 CI 上真正跑起来,需把这份**纯合成**的夹具
#: (`"data": "synthetic_only"`)放进 tests/fixtures/ —— 那个目录是
#: .gitignore 与 pre-commit 钩子都已白名单的位置。
FIXTURE = fixture_path.find("EvoPheno_Scoring_Fixtures_v1.json")
if FIXTURE is None:
    pytest.skip("找不到 EvoPheno_Scoring_Fixtures_v1.json(docs/ 已被 gitignore)",
                allow_module_level=True)

DATA = json.loads(FIXTURE.read_text())
TOLERANCE = DATA["tolerance_absolute"]
CASES = {c["name"]: c for c in DATA["cases"]}


def compare(got, want, path=""):
    """逐字段比较。整数与 None 精确,浮点按夹具声明的绝对容差。"""
    if isinstance(want, dict):
        assert isinstance(got, dict), f"{path}: 期望 dict,得到 {type(got).__name__}"
        assert set(got) >= set(want), f"{path}: 缺字段 {sorted(set(want) - set(got))}"
        for k in want:
            compare(got[k], want[k], f"{path}.{k}")
    elif isinstance(want, list):
        assert len(got) == len(want), f"{path}: 长度 {len(got)} ≠ {len(want)}"
        for i, (g, w) in enumerate(zip(got, want)):
            compare(g, w, f"{path}[{i}]")
    elif want is None or isinstance(want, (bool, str)):
        assert got == want, f"{path}: 期望 {want!r},得到 {got!r}"
    elif isinstance(want, int):
        assert got == want, f"{path}: 期望 {want},得到 {got!r}"
    else:
        assert got is not None, f"{path}: 期望 {want},得到 None"
        assert abs(got - want) <= TOLERANCE, f"{path}: {got} 与 {want} 相差超过容差"


def inputs(case, rows=None):
    """夹具合表 -> (两份不含 gold 的预测, 清单)。走的是生产路径。"""
    rows = case["rows"] if rows is None else rows
    manifest = from_rows(rows, case["scope"])
    meta = manifest["meta"]
    return (predictions_from_rows(rows, "baseline", meta["baseline_run_id"]),
            predictions_from_rows(rows, "candidate", meta["candidate_run_id"]),
            manifest)


def run_case(case, rows=None):
    base, cand, manifest = inputs(case, rows)
    return evaluate(base, cand, manifest, fingerprints=None)


# ---------------------------------------------------------------- 正向场景

@pytest.mark.parametrize("name", list(CASES))
def test_case_matches_fixture(name):
    case = CASES[name]
    compare(run_case(case), case["expected"], name)


@pytest.mark.parametrize("name", list(CASES))
def test_row_order_does_not_matter(name):
    """§4.3:随机打乱表行后结果不变。"""
    case = CASES[name]
    shuffled = list(case["rows"])
    random.Random(0).shuffle(shuffled)
    assert run_case(case, shuffled) == run_case(case)


@pytest.mark.parametrize("name", list(CASES))
def test_self_comparison_is_zero(name):
    """§4.3:同一执行器比较自身时差为零,转移表只有对角线非零。"""
    case = CASES[name]
    base, _, manifest = inputs(case)
    twin = [{**r, "run_id": manifest["meta"]["candidate_run_id"]} for r in base]
    out = evaluate(base, twin, manifest, fingerprints=None)
    p = out["paired"]
    assert (p["fixes"], p["harms"], p["net_binary"], p["net_all"]) == (0, 0, 0, 0)
    assert p["net_per_1000"] in (0.0, None)
    assert p["delta_macro_f1_pp"] in (0.0, None)
    matrix = out["transition"]["rows_baseline_columns_candidate"]
    off_diagonal = [matrix[i][j] for i in range(4) for j in range(4) if i != j]
    assert off_diagonal == [0] * 12


@pytest.mark.parametrize("name", list(CASES))
def test_identities_hold(name):
    """§3.2 的三条恒等式 —— score() 内部会在违反时抛错。"""
    case = CASES[name]
    base, cand, manifest = inputs(case)
    out = score(unify(base, cand, manifest), case["scope"])
    for run in ("baseline", "candidate"):
        s = out["pooled"][run]
        assert s["n"] == s["answered"] + s["u1"] + s["u0"] + s["x1"] + s["x0"]


def test_missing_reference_excluded_from_n_but_kept_in_keys():
    """§3.1:缺参考保留预测与成本,排除标签指标。"""
    out = run_case(CASES["two_tasks"])
    pooled = out["pooled"]["baseline"]
    assert out["n_keys"] == pooled["n"] + pooled["missing"]


# ---------------------------------------------------------------- 故障注入

def _mutate(case, mutation):
    """按 negative_checks 的描述改 candidate 侧。返回 (baseline, candidate, 清单)。"""
    base, cand, manifest = inputs(case)
    if mutation == "duplicate candidate key A/d1":
        cand.append(dict(next(r for r in cand
                              if (r["doc_key"], r["phenotype"]) == ("d1", "A"))))
    elif mutation == "remove candidate key B/d2":
        cand = [r for r in cand if (r["doc_key"], r["phenotype"]) != ("d2", "B")]
    elif mutation == "add candidate key B/d13":
        cand.append({"patient_key": "p9", "doc_key": "d13", "phenotype": "B",
                     "gold": 0, "final_state": "NEG"})
    elif mutation == "change candidate A/d3 to invalid status MAYBE":
        next(r for r in cand
             if (r["doc_key"], r["phenotype"]) == ("d3", "A"))["final_state"] = "MAYBE"
    elif mutation == "replace candidate reference mask with different missing key":
        # 预测不再携带 gold,掩码只能来自清单 —— 改掩码等于改清单,
        # 两侧无从各执一词。改成直接篡改清单,确认仍被拒。
        manifest["gold"][("d1", "A")] = None
        cand = [dict(r) for r in cand]
        cand[0] = {**cand[0], "gold": 0}
    elif mutation == "change patient for A/d1 only":
        cand = [dict(r) for r in cand]
        cand[0] = {**cand[0], "patient_key": "pX"}
    else:
        raise AssertionError(f"夹具里出现未实现的变异:{mutation}")
    return base, cand, manifest


@pytest.mark.parametrize("check", DATA["negative_checks"],
                         ids=[c["mutation"][:34] for c in DATA["negative_checks"]])
def test_negative_check_rejected_before_scoring(check):
    assert check["expect"] == "reject_before_scoring", "夹具只声明了这一种期望"
    case = CASES[check["case"]]
    base, cand, manifest = _mutate(case, check["mutation"])
    with pytest.raises(DataError):
        unify(base, cand, manifest)


# ---------------------------------------------------------------- 落盘

def test_reports_round_trip(tmp_path):
    """§4.1:两份文件可写可读,且不含任何逐例标识 —— 对外只出汇总。"""
    from evopheno import write_reports

    case = CASES["two_tasks"]
    _, _, manifest = inputs(case)
    out = run_case(case)
    paths = write_reports(out, manifest, tmp_path / "reports")
    assert sorted(p.name for p in paths) == ["paired.json", "scores.json"]

    blobs = {p.name: json.loads(p.read_text()) for p in paths}
    assert blobs["scores.json"]["expected_keys"] == case["expected"]["n_keys"]
    compare(blobs["paired.json"]["transition"], case["expected"]["transition"],
            "paired.json.transition")

    for p in paths:
        # 摘要字段先摘掉:它们是不可逆哈希,十六进制随机包含短 doc_key(如 "d9")
        # 不是泄漏,而逐字匹配分不出两者。
        blob = json.loads(p.read_text())
        for field in ("manifest_digest", "rows_digest", "reference_sha256"):
            blob.pop(field, None)
        text = json.dumps(blob, ensure_ascii=False)
        for leaked in [r["doc_key"] for r in case["rows"]] + \
                      [r["patient_key"] for r in case["rows"]]:
            assert leaked not in text, f"{p.name} 泄漏了逐例标识 {leaked}"


def test_unestimable_gives_a_reason():
    """§3.2:分母为零返回 null **和原因**。"""
    from evopheno import unestimable

    case = CASES["all_references_missing"]
    out = run_case(case)
    reasons = unestimable(out["pooled"]["baseline"])
    assert set(reasons) == {"precision", "recall", "f1", "accuracy_all",
                            "coverage", "risk", "unknown_rate", "failure_rate"}
    assert all(r["denominator"] and r["reason"] for r in reasons.values())
    assert unestimable(run_case(CASES["zero_answers"])["pooled"]["baseline"]) == {}
