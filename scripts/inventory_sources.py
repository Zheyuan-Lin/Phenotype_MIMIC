"""第一手清点一棵数据树 —— 方案 §2「逐文件记录版本、获取日期、SHA-256、行数」。

这个脚本存在的理由是**不转述**。任何关于数据的事实都必须由它在真实文件上量出来,
而不是从别处的文档抄过来 —— 抄来的事实会把别人当时的判断、口径和笔误一起带进
新研究,而且无法复核。

它只输出**形状**:路径、字节数、SHA-256、行数、列名。绝不输出数据行。
列名是 schema,不是数据;行数是计数,不是内容。

用法:
    python scripts/inventory_sources.py <root> [--out manifest.csv]
                                        [--hash-limit-mb 200] [--count-rows]
"""

from __future__ import annotations

import argparse
import csv
import gzip
import hashlib
import sys
from datetime import UTC, datetime
from pathlib import Path

CHUNK = 1 << 20
TEXTUAL = {".csv", ".tsv", ".txt", ".json"}


def sha256_of(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        while chunk := fh.read(CHUNK):
            h.update(chunk)
    return h.hexdigest()


def _open_text(path: Path):
    if path.suffix == ".gz":
        return gzip.open(path, "rt", encoding="utf-8", errors="replace", newline="")
    return path.open("r", encoding="utf-8", errors="replace", newline="")


def header_of(path: Path) -> list[str]:
    """只读第一行。表头是 schema,不是患者数据。"""
    inner = Path(path.stem).suffix if path.suffix == ".gz" else path.suffix
    if inner not in TEXTUAL:
        return []
    try:
        with _open_text(path) as fh:
            first = fh.readline()
    except OSError:
        return []
    if not first:
        return []
    return next(csv.reader([first.rstrip("\r\n")]), [])


def count_rows(path: Path) -> int | None:
    """数据行数 = 总行数 − 表头。只计数,不保留任何一行。"""
    inner = Path(path.stem).suffix if path.suffix == ".gz" else path.suffix
    if inner not in TEXTUAL:
        return None
    try:
        with _open_text(path) as fh:
            n = sum(1 for _ in fh)
    except OSError:
        return None
    return max(n - 1, 0)


def inventory(
    root: Path, *, hash_limit_mb: int, count_rows_flag: bool
) -> list[dict[str, object]]:
    limit = hash_limit_mb * (1 << 20)
    rows: list[dict[str, object]] = []
    for path in sorted(p for p in root.rglob("*") if p.is_file()):
        if path.name == ".DS_Store":
            continue
        size = path.stat().st_size
        if size <= limit:
            digest, why = sha256_of(path), ""
        else:
            digest, why = "", f"size > {hash_limit_mb} MiB,用 --hash-limit-mb 放开"
        n_rows = count_rows(path) if (count_rows_flag and size <= limit) else None
        rows.append(
            {
                "file_path": str(path.relative_to(root)),
                "n_bytes": size,
                "sha256": digest,
                "sha256_skipped_because": why,
                "n_rows": "" if n_rows is None else n_rows,
                "n_columns": len(header_of(path)) or "",
                "columns": "|".join(header_of(path)),
                "mtime_utc": datetime.fromtimestamp(
                    path.stat().st_mtime, tz=UTC
                ).isoformat(timespec="seconds"),
            }
        )
    return rows


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("root", type=Path)
    ap.add_argument("--out", type=Path, default=None)
    ap.add_argument("--hash-limit-mb", type=int, default=200)
    ap.add_argument("--count-rows", action="store_true")
    args = ap.parse_args(argv)

    root = args.root.expanduser().resolve()
    if not root.is_dir():
        print(f"不是目录: {root}", file=sys.stderr)
        return 2

    rows = inventory(
        root, hash_limit_mb=args.hash_limit_mb, count_rows_flag=args.count_rows
    )

    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        with args.out.open("w", newline="", encoding="utf-8") as fh:
            w = csv.DictWriter(fh, fieldnames=list(rows[0]) if rows else [])
            w.writeheader()
            w.writerows(rows)
        print(f"清单已写入 {args.out}\n")

    print(f"# {root}\n")
    print(f"{'file':<58} {'bytes':>14} {'rows':>10}  sha256")
    print("-" * 110)
    total = 0
    for r in rows:
        total += int(r["n_bytes"])
        digest = r["sha256"][:16] + "…" if r["sha256"] else "(跳过)"
        print(
            f"{str(r['file_path']):<58} {int(r['n_bytes']):>14,} "
            f"{str(r['n_rows']):>10}  {digest}"
        )
    print("-" * 110)
    print(f"{len(rows)} 个文件,合计 {total:,} bytes ({total / (1<<30):.2f} GiB)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
