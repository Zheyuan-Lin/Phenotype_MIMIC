"""夹具的查找路径,只定义一次。

先找 docs/,再找 tests/fixtures/。`docs/` 已被 .gitignore 排除,所以干净克隆上
两处都会落空 —— 那时调用方跳过整个模块,而不是在收集阶段就崩。
"""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def find(name):
    for candidate in (ROOT / "docs" / name,
                      ROOT / "docs" / "EvoPheno_Design_v1.1" / "fixtures" / name,
                      ROOT / "tests" / "fixtures" / name):
        if candidate.is_file():
            return candidate
    return None
