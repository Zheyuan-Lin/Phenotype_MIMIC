"""E00 暴露审计的过滤层 —— 方案 §1。

核心要验的不是「能不能提出键」,而是「除了键之外什么都提不出来」。
所有夹具都是合成的,不碰任何真实历史数据。
"""

from __future__ import annotations

import csv
import re

import pytest

from cv1.exposure.audit import (
    FORBIDDEN_PATTERNS,
    IDENTIFIER_COLUMNS,
    FilterBreach,
    assert_output_clean,
    audit,
    classify,
    discover,
    harvest,
)


@pytest.fixture
def fake_history(tmp_path):
    """一棵合成的「历史项目」树,长得像真的那棵。"""
    root = tmp_path / "old-project"

    results = root / "experiments" / "results" / "mimic4" / "confidence" / "m1"
    results.mkdir(parents=True)
    with (results / "predictions.csv").open("w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["subject_id", "hadm_id", "phenotype", "prediction",
                    "gold_label", "p_yes", "S3", "score"])
        w.writerow(["10001217", "24597018", "hypertension", "1", "1", "0.97", "0.03", "3.4"])
        w.writerow(["10002428", "23473524", "hypertension", "0", "1", "0.41", "0.41", "-0.3"])

    reference = root / "experiments" / "reference"
    reference.mkdir(parents=True)
    with (reference / "splits.csv").open("w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["subject_id", "split", "fold"])
        w.writerow(["10001217", "test", "2"])
        w.writerow(["10005817", "val", "0"])

    filters = root / "data" / "filters"
    filters.mkdir(parents=True)
    with (filters / "test_subject_ids.csv").open("w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["subject_id"])
        w.writerow(["10009049"])

    # 噪声:不含标识列,应被整体忽略
    (root / "experiments" / "tfidf_keywords.csv").write_text(
        "term,weight\ndiabetes,0.84\n", encoding="utf-8"
    )
    # 噪声:不是 csv
    (root / "README.md").write_text("# old project\n", encoding="utf-8")
    # 噪声:虚拟环境里的 csv 不该被扫
    venv = root / ".venv" / "lib"
    venv.mkdir(parents=True)
    (venv / "data.csv").write_text("subject_id\n99999999\n", encoding="utf-8")

    return root


# ------------------------------------------------------ 只有键能通过

def test_only_identifier_values_reach_the_output(fake_history, tmp_path):
    """逐列检查,而不是全文搜字符串。

    来源路径里出现 ``predictions.csv`` 是**应该**的 —— 方案 §1 要求保留依据,
    不记来源就无法核查这条排除键从哪来。要挡的是预测**值**,不是文件名。
    """
    out = tmp_path / "controlled"
    summary = audit([fake_history], out)

    with (out / "exposure.csv").open(encoding="utf-8") as fh:
        reader = csv.DictReader(fh)
        assert reader.fieldnames == ["group_key", "exposure_type", "source", "basis"]
        rows = list(reader)

    assert rows, "合成历史树里有标识列,不该一行都提不出来"

    # 键的形状:只能是 <标识列名>=<值>
    for r in rows:
        assert re.fullmatch(r"(subject_id|patient_id)=\d+", r["group_key"]), r["group_key"]
        assert r["exposure_type"] in {"human", "compute", "unknown"}

    # 分数、概率、标签、表型名:在 group_key / exposure_type / basis 里一个都不许有
    guarded = " ".join(f"{r['group_key']} {r['exposure_type']} {r['basis']}" for r in rows)
    for leaked in ("0.97", "0.41", "0.03", "3.4", "-0.3",
                   "gold_label", "p_yes", "S3", "hypertension"):
        assert leaked not in guarded, f"{leaked!r} 泄漏进了暴露清单"

    # source 列只能是相对路径,不能携带任何值
    for r in rows:
        assert not r["source"].startswith("/")
        assert "," not in r["source"]

    # 键确实提出来了
    assert {"subject_id=10001217", "subject_id=10009049"} <= {r["group_key"] for r in rows}
    assert summary["patients_exposed"] >= 1


def test_summary_carries_counts_only_never_keys(fake_history, tmp_path):
    summary = audit([fake_history], tmp_path / "controlled")
    blob = repr(summary)
    for key in ("10001217", "10002428", "10005817", "10009049"):
        assert key not in blob, "摘要里不得出现任何患者键"
    assert set(summary) >= {"files_scanned", "contacts", "patients_exposed",
                            "patients_unknown"}


def test_rows_without_patient_columns_are_skipped(fake_history):
    path = fake_history / "experiments" / "tfidf_keywords.csv"
    assert harvest(path, fake_history) == []


def test_virtualenv_is_not_scanned(fake_history):
    found = [str(p.relative_to(fake_history)) for p in discover(fake_history)]
    assert not any(".venv" in f for f in found)
    assert "README.md" not in found


# ------------------------------------------------------ 分类规则

@pytest.mark.parametrize("path,expected", [
    ("experiments/results/mimic4/m1/predictions.csv", "compute"),
    ("experiments/reference/records_mimic4.csv", "compute"),
    ("reports/wave2/ledger.csv", "human"),
    ("experiments/reference/pilot_n24.csv", "human"),
    ("data/filters/golden_labels.csv", "human"),
    ("data/filters/test_subject_ids.csv", "human"),
    ("something/unrecognised.csv", "unknown"),
])
def test_path_classification(path, expected):
    kind, why = classify(path)
    assert kind == expected
    assert why


def test_unrecognised_paths_default_to_unknown_not_clean():
    """方案 §1:不能把无法核对写成没有重叠。"""
    kind, _ = classify("mystery/file.csv")
    assert kind == "unknown"
    assert kind != "none"


def test_unknown_only_patient_is_not_marked_exposed(tmp_path):
    root = tmp_path / "h"
    (root / "mystery").mkdir(parents=True)
    with (root / "mystery" / "file.csv").open("w", newline="", encoding="utf-8") as fh:
        w = csv.writer(fh)
        w.writerow(["subject_id"])
        w.writerow(["42"])

    out = tmp_path / "out"
    summary = audit([root], out)
    assert summary["patients_unknown"] == 1
    assert summary["patients_exposed"] == 0
    rows = list(csv.DictReader((out / "eligibility.csv").open(encoding="utf-8")))
    assert rows[0]["status"] == "unknown"


def test_any_real_exposure_overrides_unknown(tmp_path):
    """同一患者既出现在 unknown 来源又出现在 results 里 → exposed。"""
    root = tmp_path / "h"
    (root / "mystery").mkdir(parents=True)
    (root / "results").mkdir(parents=True)
    for sub, name in ((root / "mystery", "file.csv"), (root / "results", "predictions.csv")):
        with (sub / name).open("w", newline="", encoding="utf-8") as fh:
            w = csv.writer(fh)
            w.writerow(["subject_id"])
            w.writerow(["42"])

    out = tmp_path / "out"
    summary = audit([root], out)
    assert summary["patients_exposed"] == 1
    assert summary["patients_unknown"] == 0


# ------------------------------------------------------ 过滤层自检

@pytest.mark.parametrize("column", [
    "score", "logprob_1", "p_yes", "gold_label", "prediction", "y_true",
    "threshold", "macro_f1", "auroc", "note_text", "evidence_span",
])
def test_forbidden_output_columns_raise(column):
    with pytest.raises(FilterBreach, match="禁止模式"):
        assert_output_clean(["group_key", column])


def test_clean_output_columns_pass():
    assert_output_clean(["group_key", "exposure_type", "source", "basis"])
    assert_output_clean(["group_key", "status", "exposure_types"])


def test_identifier_whitelist_has_no_value_columns():
    for col in IDENTIFIER_COLUMNS:
        for pattern in FORBIDDEN_PATTERNS:
            assert not pattern.search(col), f"白名单里的 {col} 命中了禁止模式"


def test_eligible_for_t_is_not_produced_here(fake_history, tmp_path):
    """可入 T 是余集,必须在抽样框建立后算 —— 不能由审计脚本凭空产生。"""
    out = tmp_path / "controlled"
    summary = audit([fake_history], out)
    rows = list(csv.DictReader((out / "eligibility.csv").open(encoding="utf-8")))
    assert {r["status"] for r in rows} <= {"exposed", "unknown"}
    assert "eligible_for_T" in str(summary["note"])
