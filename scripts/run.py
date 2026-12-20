#!/usr/bin/env python3
"""运行一份实验配置。

    # 预排每个首轮输入并按端点 tokenizer 计数,不发预测请求
    python3 scripts/run.py --config runs/z-oss120.json --out $RUNS/z-oss120 --measure

    # 干跑:真实正文走完整链路,回复由本地桩给出,不出本机
    python3 scripts/run.py --config runs/z-oss120.json --out $RUNS/dry --patients 5 --dry-run

    # 真实运行;中断后同一命令续跑
    python3 scripts/run.py --config runs/z-oss120.json --out $RUNS/z-oss120

--out 必须在受控区(如 /labs/sarkerlab/zlin252/mipa/runs/),仓库内路径会被拒绝;
不要用 /tmp:events.jsonl 含病历原文。

端点身份由受控环境注入:EVO_<ALIAS>_{MODEL,ROUTE,API,CONTEXT},EVO_ALLOWED_HOSTS。
正文不打印、不进摘要;本脚本只输出聚合数字。
"""

import argparse
import asyncio
import hashlib
import json
import pathlib
import statistics
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from evopheno import DataError, data, prompts, runner, scoring, strategies  # noqa: E402
from evopheno.client import Client, Endpoint, endpoint_from_env, render  # noqa: E402
from evopheno.config import RunConfig                              # noqa: E402
from evopheno.skills import criteria as _criteria                  # noqa: E402
from evopheno.skills.definitions import load_library               # noqa: E402
from evopheno.task import TaskInput                                # noqa: E402


def dry_transport(model):
    """本地桩:Agent 提示下直接提交,其余角色回单字段标签。不出本机。"""
    async def send(url, body, timeout):
        system = body["messages"][0]["content"] if "messages" in body else body["prompt"]
        reply = ('{"action": "submit", "args": {"label": 0}}'
                 if '"action": "submit"' in system else '{"label": 0}')
        return {"model": model, "usage": {"prompt_tokens": 0, "completion_tokens": 0},
                "choices": [{"message": {"content": reply}, "text": reply,
                             "finish_reason": "stop"}]}
    return send


async def char_estimate(endpoint, body):
    """干跑用的保守估计(约 3 字符/token)。不能用来声称全文装得下。"""
    return len(json.dumps(body, ensure_ascii=False)) // 3


def make_clients(config, *, dry_run, context):
    by_alias, clients = {}, {}
    for role, alias in config.models.items():
        if alias not in by_alias:
            if dry_run:
                endpoint = Endpoint(alias=alias, model=f"dry-{alias}",
                                    base_url="http://localhost/dry", api="chat",
                                    allowed_hosts=("localhost",), context_tokens=context)
                by_alias[alias] = Client(endpoint, concurrency=config.concurrency,
                                         transport=dry_transport(endpoint.model),
                                         count_tokens=char_estimate)
            else:
                by_alias[alias] = Client(endpoint_from_env(alias),
                                         concurrency=config.concurrency)
        clients[role] = by_alias[alias]
    return clients


async def measure(tasks, base, library, client, config, *, width=16):
    """E02a:预排每个首轮输入并按端点 tokenizer 计数,不发预测请求。超限数必须为 0。

    只调 /apply-template 与 /tokenize;并发 `width` 路,每 500 个任务打印一次进度。
    """
    max_tokens = config.decoding.get("max_tokens", 256)
    role = "zeroshot" if config.strategy == "zeroshot" else "agent"
    notes, sizes, over = {}, [], 0
    sem = asyncio.Semaphore(width)

    async def one(row):
        if row["doc_key"] not in notes:
            notes[row["doc_key"]] = data.read_note(base, row["doc_key"], row["note_sha256"])
        task = TaskInput(row["doc_key"], row["phenotype"], library.read(row["phenotype"]),
                         notes[row["doc_key"]])
        body = {"model": client.endpoint.model,
                **render(client.endpoint.api, prompts.single(role, task, config.prompt_block))}
        async with sem:
            return await client._count(client.endpoint, body)

    for start in range(0, len(tasks), 500):
        batch = await asyncio.gather(*(one(r) for r in tasks[start:start + 500]))
        sizes += batch
        over += sum(n + max_tokens > client.endpoint.context_tokens for n in batch)
        print(f"  已计数 {len(sizes)}/{len(tasks)},超限 {over}", flush=True)
    sizes.sort()
    return {"tasks": len(sizes), "median": statistics.median(sizes),
            "p95": sizes[int(0.95 * (len(sizes) - 1))], "max": sizes[-1],
            "context_tokens": client.endpoint.context_tokens,
            "output_reserve": max_tokens, "over_limit": over}


def load_opinions(config, tasks, library):
    """arbitrate 的两份缓存意见:同分区、同清单、同定义卡,逐键核对后读入。

    返回 (opinions, fingerprints)。意见是预测产物 —— 这里不读、也读不到参考。
    """
    want = {"split": config.split,
            "tasks_sha256": data.sha256(json.dumps(tasks, sort_keys=True)),
            "cards": library.digest()}
    opinions, prints = {}, {}
    for role, path in sorted(config.opinions.items()):
        run_dir = pathlib.Path(path)
        meta = json.loads((run_dir / "run.json").read_text())
        got = {"split": meta["config"]["split"], "tasks_sha256": meta["tasks_sha256"],
               "cards": meta["cards"]}
        for field, value in want.items():
            if got[field] != value:
                raise DataError(f"意见 {role}({path})的 {field} 与本次运行不同")
        raw = (run_dir / "predictions.csv").read_bytes()
        opinions[role] = scoring.load_predictions(run_dir / "predictions.csv", tasks,
                                                  split=config.split)
        prints[role] = {"run_id": meta["config"]["run_id"],
                        "config_digest": meta["config_digest"],
                        "predictions_sha256": hashlib.sha256(raw).hexdigest()}
    return opinions, prints


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--config", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--patients", type=int, default=None,
                    help="只跑按患者键排序的前 N 位的全部住院(试跑)")
    ap.add_argument("--measure", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--dry-context", type=int, default=131072)
    ap.add_argument("--resolve-unanswered", action="store_true",
                    help="核查服务记录后,把发出无回执的任务统一记 FAIL(INTERRUPTED)")
    args = ap.parse_args()

    config = RunConfig.load(json.loads(pathlib.Path(args.config).read_text()))
    base = data.root()
    data.check_sealed(base)
    library = load_library(base / config.cards if not pathlib.Path(config.cards).is_absolute()
                           else config.cards)
    criteria = None
    if config.criteria:
        criteria = _criteria.load(json.loads((base / config.criteria).read_text()),
                                  library)

    docs = data.roster(base, config.split, patients=args.patients)
    tasks = data.expand(data.note_hashes(base, [d for d, _ in docs]))
    library.covers({t["phenotype"] for t in tasks})
    clients = make_clients(config, dry_run=args.dry_run, context=args.dry_context)
    print(f"{config.split}:{len(docs)} 份小结,{len(tasks)} 个任务")

    if args.measure:
        print(json.dumps(asyncio.run(measure(tasks, base, library, clients["main"], config)),
                         indent=1))
        return 0

    opinions = prints = None
    if config.strategy == "arbitrate":
        opinions, prints = load_opinions(config, tasks, library)
    counts = asyncio.run(runner.run(
        config, tasks, load_note=lambda d, h: data.read_note(base, d, h),
        library=library, clients=clients, strategy=strategies.build(config, opinions),
        out_dir=args.out, criteria=criteria, opinions=prints,
        resolve_unanswered=args.resolve_unanswered))
    print("终态分布:", json.dumps(counts))
    peak = {role: c.peak_in_flight for role, c in clients.items()}
    print("在途峰值:", json.dumps(peak))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except DataError as err:
        print(f"拒绝:{err}", file=sys.stderr)
        sys.exit(1)
