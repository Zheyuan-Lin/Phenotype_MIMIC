"""分包边界 —— 依赖必须单向,评分器必须能脱离 Agent 侧单独加载。

规范 §4.2 把两份夹具分开给,前提是两个模块可独立验收。如果顶层 __init__ 直接
import 三个子包,导入任何一个都会连带另外两个,那条独立性就只剩文档上的说法。
"""

import re
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
PACKAGE = ROOT / "evopheno"
#: 允许的方向。写死在这里,改了架构就得先改这张表。
ALLOWED = {"skills": {"contract"}, "runtime": {"contract", "skills"},
           "scoring": {"contract"}}


@pytest.mark.parametrize("sub", sorted(ALLOWED))
def test_dependencies_point_one_way(sub):
    found = set()
    for module in sorted((PACKAGE / sub).glob("*.py")):
        found |= set(re.findall(r"from \.\.(\w+)", module.read_text()))
    assert found <= ALLOWED[sub], f"{sub} 多依赖了 {sorted(found - ALLOWED[sub])}"


def test_scoring_loads_without_the_agent_side():
    """`import evopheno.scoring` 不得把 skills 或 runtime 拉进来。"""
    code = ("import sys, evopheno.scoring;"
            "print([m for m in sys.modules if m.startswith('evopheno.') and"
            " ('skills' in m or 'runtime' in m)])")
    out = subprocess.run([sys.executable, "-c", code], cwd=ROOT,
                         capture_output=True, text=True, check=True)
    assert out.stdout.strip() == "[]", f"评分器拉进了 {out.stdout.strip()}"


def test_top_level_names_still_resolve():
    import evopheno
    for name in evopheno.__all__:
        assert getattr(evopheno, name) is not None
    with pytest.raises(AttributeError):
        evopheno.no_such_thing
