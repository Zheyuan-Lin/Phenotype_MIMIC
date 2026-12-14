"""路径护栏、提示词指纹与数据契约。

这些测试守的是「仓库里不应该有数据」这条线,以及冻结产物的字节是否还是
签署时的那些字节。
"""

from __future__ import annotations

import csv

import pytest

from cohort_validity.config.paths import (
    ENV_VAR,
    DataRootNotConfigured,
    data_root,
    repo_root,
    subtree,
)
from cohort_validity.contract.schemas import COMMON_COLUMNS, TABLES, table
from cohort_validity.prompts import REQUIRED_PLACEHOLDERS, fingerprints, load

REPO = repo_root()


# ------------------------------------------------------- 路径护栏

def test_missing_env_var_raises_instead_of_guessing(monkeypatch):
    monkeypatch.delenv(ENV_VAR, raising=False)
    with pytest.raises(DataRootNotConfigured, match=ENV_VAR):
        data_root()


def test_relative_path_is_refused(monkeypatch):
    monkeypatch.setenv(ENV_VAR, "relative/path")
    with pytest.raises(DataRootNotConfigured, match="必须是绝对路径"):
        data_root()


def test_nonexistent_root_is_refused(monkeypatch, tmp_path):
    monkeypatch.setenv(ENV_VAR, str(tmp_path / "nope"))
    with pytest.raises(DataRootNotConfigured, match="不存在"):
        data_root()


def test_subtree_requires_the_subdirectory_to_exist(monkeypatch, tmp_path):
    monkeypatch.setenv(ENV_VAR, str(tmp_path))
    with pytest.raises(DataRootNotConfigured, match="缺少子树"):
        subtree("raw")
    (tmp_path / "raw").mkdir()
    assert subtree("raw") == tmp_path / "raw"


def test_unknown_subtree_is_refused(monkeypatch, tmp_path):
    monkeypatch.setenv(ENV_VAR, str(tmp_path))
    with pytest.raises(KeyError, match="未知子树"):
        subtree("somewhere_else")


def test_repo_contains_no_data_tree():
    """仓库里不应存在 data/ —— 受限数据住在 CV_DATA_ROOT 指向的受控区。"""
    assert not (REPO / "data").exists(), (
        "仓库根目录出现了 data/。受限数据必须留在受控区之外的仓库之外。"
    )


# ------------------------------------------------------- 提示词

def test_prompt_placeholders_are_present_in_both_versions():
    for v in ("P0", "P1"):
        tpl = load(v)
        for ph in REQUIRED_PLACEHOLDERS:
            assert ph in tpl.user, f"{v} 缺少 {ph}"


def test_prompt_hashes_are_stable():
    first = fingerprints()
    assert first == fingerprints()
    assert len(first["P0"]["combined_sha256"]) == 64


def test_p0_and_p1_share_the_system_message():
    """P1 只改用户消息。系统信息、模型、读出、原文、分区不变(方案 §10)。"""
    assert load("P0").system == load("P1").system
    assert load("P0").user != load("P1").user


def test_note_is_escaped_reversibly_and_keeps_its_structure():
    tpl = load("P0")
    note = 'Line one\n\nLine two with "quotes" and [**2101-10-20**]'
    rendered = tpl.render_user(definition="D", note_text=note)
    import json
    # 渲染后的 JSON 字符串必须能原样解回去 —— 段落、引号和占位符都不能丢
    start = rendered.index('"', rendered.index("Discharge summary"))
    payload = rendered[start:rendered.index("\n\nDoes the note", start)]
    assert json.loads(payload) == note


def test_unknown_prompt_version_is_refused():
    with pytest.raises(ValueError, match="只有 P0 与 P1"):
        load("P2")


# ------------------------------------------------------- 数据契约

def test_every_table_has_a_primary_key_drawn_from_its_columns():
    for t in TABLES:
        assert t.primary_key, f"{t.name} 没有主键"
        for col in t.primary_key:
            assert col in t.columns, f"{t.name} 的主键列 {col} 不在列定义里"


def test_every_table_carries_version_and_owner():
    for t in TABLES:
        for col in COMMON_COLUMNS:
            assert col in t.all_columns, f"{t.name} 缺少 {col}"


def test_templates_on_disk_match_the_contract():
    """模板由契约生成。任何一张对不上就说明有人手工编辑了模板。"""
    for t in TABLES:
        path = REPO / "templates" / f"{t.name}.csv"
        assert path.is_file(), f"缺少模板 {path.name},跑 scripts/generate_templates.py"
        with path.open(encoding="utf-8") as fh:
            rows = list(csv.reader(fh))
        assert rows[0] == list(t.all_columns), f"{t.name}.csv 的表头与契约不符"


def test_templates_are_empty():
    """模板是空表。出现数据行即说明受限数据被写进了仓库。"""
    for t in TABLES:
        path = REPO / "templates" / f"{t.name}.csv"
        with path.open(encoding="utf-8") as fh:
            rows = [r for r in csv.reader(fh) if r]
        assert len(rows) == 1, f"{t.name}.csv 有 {len(rows) - 1} 个数据行,必须是空表"


def test_request_map_is_custodian_only():
    """随机键到患者的映射是隔离的关键,只有保管人可读(方案 §4)。"""
    assert table("request_map").visible_to == ("custodian",)
    assert "model_runner" not in table("request_map").visible_to
    assert "model_runner" in table("requests").visible_to


def test_unknown_table_is_refused():
    with pytest.raises(KeyError, match="契约中没有表"):
        table("nope")
