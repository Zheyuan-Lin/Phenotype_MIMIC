"""让分到子目录里的测试仍能 `import evopheno`,并统一夹具的查找路径。

pytest 默认把每个测试文件自己的目录放进 sys.path。测试分到 tests/<子包>/ 之后
那个目录就不再是仓库根,所以这里显式把根目录和 tests/ 都加进去 ——
conftest.py 在子目录的测试模块之前被加载,所以这件事发生得够早。
"""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for path in (ROOT, ROOT / "tests"):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))
