"""提交前闸门 —— 任何一条不过就**拒绝启动**,而不是跑完 8,256 个任务才发现。

放在作业开头而不是人工检查清单里,是因为 09 的 T2 前置条件(定义批准、数据核验、
权限测试、端点验收)每一条都能让整轮结果作废,而它们都是机器可查的。

    python3 scripts/slurm/preflight.py --split build --alias oss120
"""

import argparse
import csv
import json
import os
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2]))

from evopheno import DataError, Library                       # noqa: E402
from evopheno.contract import ALLOWED_SPLITS, PHENOTYPES      # noqa: E402
from evopheno.skills import prompts                           # noqa: E402
from evopheno.skills.definitions import CARD_FIELDS, card_digest  # noqa: E402

CHECKS = []


def check(name):
    def wrap(fn):
        CHECKS.append((name, fn))
        return fn
    return wrap


@check("分区在本轮白名单内")
def _split(args):
    if args.split not in ALLOWED_SPLITS:
        raise DataError(f"{args.split!r} 不在 {list(ALLOWED_SPLITS)} —— "
                        "Val 与 Test 本轮关闭(§01.1、§09)")
    return args.split


@check("定义卡已签核冻结")
def _cards(args):
    path = pathlib.Path(args.cards)
    if not path.is_file():
        raise DataError(f"找不到冻结卡包 {path} —— 先由两位复核者填 review_template.json,"
                        "再用 prepare.py 生成。草稿包不能跑真实分区。")
    frozen = json.loads(path.read_text())
    cards = frozen["cards"] if isinstance(frozen, dict) else frozen
    if len(cards) != len(PHENOTYPES):
        raise DataError(f"冻结包有 {len(cards)} 张卡,应为 {len(PHENOTYPES)}")
    drift = [c["phenotype"] for c in cards
             if card_digest({k: c[k] for k in CARD_FIELDS}) != c["sha256"]]
    if drift:
        raise DataError(f"这些卡的摘要与内容不符:{drift}")
    library = Library(cards)
    if library.provisional():
        raise DataError(f"仍有未定稿的卡 {library.provisional()} —— "
                        "PENDING 只能跑合成测试(§03.1)")
    return f"{len(cards)} 张,definitions_sha256="  \
           f"{(frozen.get('definitions_sha256') or '?')[:16]}"


@check("提示词模板是批准的那一版")
def _prompts(args):
    return prompts.check_registry()


@check("端点能力已核验")
def _capabilities(args):
    path = pathlib.Path(args.capabilities)
    if not path.is_file():
        raise DataError(f"找不到 {path} —— 先跑 t0.py 填能力表(§09 T0)")
    rows = {r["alias"]: r for r in csv.DictReader(open(path))}
    row = rows.get(args.alias)
    if row is None:
        raise DataError(f"能力表里没有别名 {args.alias!r}")
    if row["status"].startswith("BLOCK") or row["status"] == "UNVERIFIED":
        raise DataError(f"{args.alias} 的状态是 {row['status']} —— T0 未通过")
    limit = row.get("context_limit", "")
    if not limit or limit == "UNKNOWN":
        raise DataError(f"{args.alias} 的 context_limit 仍是 UNKNOWN —— "
                        "上下文放不下全文时 D 用不了 NO_MENTION,"
                        "两条臂的可达状态会不同,比较不成立")
    return f"status={row['status']} context={limit}"


@check("受控区语料完整")
def _corpus(args):
    root = pathlib.Path(os.environ.get("E01_DATA_ROOT", ""))
    if not root.is_dir():
        raise DataError("E01_DATA_ROOT 未设置或不存在 —— 正文不在仓库内,"
                        "且按集群条款不得外带,必须在受控区就地构建")
    manifest = root / "raw" / "MANIFEST.csv"
    split_csv = root / "controlled" / "split.csv"
    for path in (manifest, split_csv, root / "sealed" / "reference.csv"):
        if not path.is_file():
            raise DataError(f"缺 {path.relative_to(root)}")
    rows = list(csv.DictReader(open(split_csv)))
    wanted = [r for r in rows if r["split"] == args.split]
    missing = [r["doc_key"] for r in wanted
               if not (root / "raw" / "notes" / f"{r['doc_key']}.txt").is_file()]
    if missing:
        raise DataError(f"{len(missing)} 份正文缺失,例如 {missing[:3]}")
    return f"{args.split} {len(wanted)} 份正文齐全,共 {len(rows)} 份"


@check("注入的端点配置齐全")
def _endpoint(args):
    prefix = f"EVO_{args.alias.upper()}_"
    missing = [prefix + k for k in ("MODEL", "ROUTE", "REVISION", "TEMPLATE")
               if not os.environ.get(prefix + k, "").strip()]
    if missing:
        raise DataError(f"缺环境变量 {missing} —— served_model_id、路由、部署版本和"
                        "模板标识由受控环境注入,不写进配置或仓库(§04.1)")
    if os.environ.get("EVO_TOKEN") and os.environ.get("EVO_TLS") != "1":
        raise DataError("设了 EVO_TOKEN 但没开 EVO_TLS —— 凭据不走明文 HTTP")
    return os.environ[prefix + "MODEL"]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--split", required=True)
    parser.add_argument("--alias", required=True)
    parser.add_argument("--cards", default="controlled/frozen_cards.json")
    parser.add_argument("--capabilities", default="preflight/capabilities.csv")
    args = parser.parse_args()

    failures = 0
    for name, fn in CHECKS:
        try:
            detail = fn(args)
            print(f"  [通过] {name}: {detail}")
        except DataError as err:
            failures += 1
            print(f"  [阻断] {name}: {err}")
    print(f"\n{len(CHECKS) - failures}/{len(CHECKS)} 项通过")
    if failures:
        print("前置条件未满足,不提交 —— 09 的 T2 前置每一条都能让整轮结果作废。")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
