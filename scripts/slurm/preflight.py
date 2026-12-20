"""提交前闸门 —— 任何一条不过就拒绝启动,而不是跑完几千个任务才发现。

    python3 scripts/slurm/preflight.py --config runs/z-oss120.json
"""

import argparse
import csv
import json
import os
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2]))

from evopheno import DataError, data                           # noqa: E402
from evopheno.config import RunConfig                          # noqa: E402
from evopheno.core import PHENOTYPES                           # noqa: E402
from evopheno.skills import criteria                           # noqa: E402
from evopheno.skills.definitions import load_library           # noqa: E402

CHECKS = []


def check(name):
    def wrap(fn):
        CHECKS.append((name, fn))
        return fn
    return wrap


@check("配置合法")
def _config(args, config):
    return f"{config.run_id} split={config.split} strategy={config.strategy} " \
           f"models={config.models} digest={config.digest()}"


@check("定义卡齐全且摘要一致")
def _cards(args, config):
    library = load_library(args.cards)
    library.covers(PHENOTYPES)
    return f"{len(PHENOTYPES)} 张,digest={library.digest()}"


@check("条件集与卡逐字一致")
def _criteria(args, config):
    if not config.criteria:
        return "本配置未开放 S10"
    blob = json.loads(pathlib.Path(config.criteria).read_text())
    if not blob.get("approved"):
        raise DataError("条件集 approved 为假 —— 结构读法应与定义卡一同确认")
    loaded = criteria.load(blob, load_library(args.cards))
    return f"digest={loaded['digest'][:16]}"


@check("端点已通过 T0")
def _capabilities(args, config):
    path = pathlib.Path(args.capabilities)
    if not path.is_file():
        raise DataError(f"找不到 {path} —— 先跑 t0.py")
    rows = {r["alias"]: r for r in csv.DictReader(open(path))}
    out = []
    for alias in sorted(set(config.models.values())):
        row = rows.get(alias)
        if row is None or row["status"] != "VERIFIED":
            raise DataError(f"{alias} 未通过 T0({row and row['status']})")
        want = os.environ.get(f"EVO_{alias.upper()}_MODEL", "")
        if row["model"] != want:
            raise DataError(f"{alias} 的 T0 模型 {row['model']!r} 与当前注入 {want!r} 不符")
        out.append(f"{alias}:{row['context_tokens']}")
    return " ".join(out)


@check("参考已封存(预测侧读不到)")
def _sealed(args, config):
    data.check_sealed(data.root())
    return "sealed/ 不可读"


@check("受控区语料完整")
def _corpus(args, config):
    base = data.root()
    docs = data.roster(base, config.split)
    data.note_hashes(base, [d for d, _ in docs])
    missing = [d for d, _ in docs if not (base / "raw" / "notes" / f"{d}.txt").is_file()]
    if missing:
        raise DataError(f"{len(missing)} 份正文缺失,例如 {missing[:3]}")
    return f"{config.split} {len(docs)} 份小结,分区核验通过"


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--config", required=True)
    ap.add_argument("--cards", default=None, help="缺省取配置里的 cards,相对受控区")
    ap.add_argument("--capabilities", default="preflight/capabilities.csv")
    args = ap.parse_args()

    failures = 0
    try:
        config = RunConfig.load(json.loads(pathlib.Path(args.config).read_text()))
    except DataError as err:
        print(f"  [阻断] 配置合法: {err}")
        return 1
    if args.cards is None:
        args.cards = str(pathlib.Path(os.environ.get("E01_DATA_ROOT", ".")) / config.cards)
    for name, fn in CHECKS:
        try:
            print(f"  [通过] {name}: {fn(args, config)}")
        except (DataError, OSError) as err:
            failures += 1
            print(f"  [阻断] {name}: {err}")
    print(f"\n{len(CHECKS) - failures}/{len(CHECKS)} 项通过")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
