"""从数据契约生成 templates/ 下的空表。

模板是**空表** —— 只有表头和一行注释,不含任何数据。运行这个脚本是幂等的:
契约变了就重新生成,审阅者看到的表头永远等于代码实际写的表头。
"""

from __future__ import annotations

import csv
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from cohort_validity.contract.schemas import TABLES  # noqa: E402

OUT = Path(__file__).resolve().parents[1] / "templates"


def main() -> int:
    OUT.mkdir(exist_ok=True)
    written = []
    for t in TABLES:
        path = OUT / f"{t.name}.csv"
        with path.open("w", newline="", encoding="utf-8") as fh:
            w = csv.writer(fh)
            w.writerow(t.all_columns)
        written.append((t.group, t.name, len(t.all_columns)))

    readme = OUT / "README.md"
    lines = [
        "# 数据契约空表(方案 §20)",
        "",
        "由 `scripts/generate_templates.py` 从 `cohort_validity/contract/schemas.py` 生成。",
        "**不要手工编辑** —— 改契约,然后重新生成。",
        "",
        "这些文件是空表:只有表头。任何一张出现数据行都说明受限数据被写进了",
        "仓库,pre-commit 钩子会拒绝提交。",
        "",
        "| 表组 | 表 | 一行代表 | 列数 | 可见角色 |",
        "|---|---|---|---:|---|",
    ]
    for t in TABLES:
        lines.append(
            f"| {t.group} | `{t.name}` | {t.row_means} | {len(t.all_columns)} | "
            f"{', '.join(t.visible_to)} |"
        )
    lines += ["", "## 核查要求", ""]
    for t in TABLES:
        lines.append(f"- **`{t.name}`** — 主键 `{', '.join(t.primary_key)}`。{t.check}")
    lines.append("")
    readme.write_text("\n".join(lines), encoding="utf-8")

    for group, name, ncol in written:
        print(f"  {group:40s} {name:15s} {ncol:3d} 列")
    print(f"\n{len(written)} 张空表 + README.md 已写入 {OUT}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
