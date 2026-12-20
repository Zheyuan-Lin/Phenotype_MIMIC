"""Runner —— 任务清单与实验配置 → 已完成任务和运行统计(docs 03、05)。

运行目录(留在获准区域):

    run.json         配置、输入摘要、端点指纹、模板摘要
    tasks.csv        从独立名册展开的任务键
    events.jsonl     每次请求、回复与工具调用
    results.jsonl    单写入者每项追加一条终态,作为恢复依据
    predictions.csv  全部任务完成后从 results 导出

单进程异步。所有写入都发生在事件循环线程里,一个目录只允许一个写入者(.lock)。

恢复规则(R2):已有终态 → 跳过;`events` 里有 `sent` 但没有终态 → **发出后无回执**,
停下等人工核查服务记录,不自动当成未执行;两者都没有 → 继续。
"""

import asyncio
import csv
import json
import os

from . import data, prompts
from .core import FINAL_STATES, ConfigBlocked, fail
from .client import ContextExceeded
from .task import Budget, BudgetExhausted, Context, TaskInput

PREDICTION_FIELDS = ("run_id", "split", "doc_key", "phenotype", "final_state",
                     "note_sha256")


def _key(row):
    return row["doc_key"], row["phenotype"]


def read_jsonl(path):
    """逐行解析。损坏行或尾部半行即拒绝 —— 先隔离检查,不跳过。"""
    if not path.exists():
        return []
    blob = path.read_bytes()
    if blob and not blob.endswith(b"\n"):
        fail(f"{path.name} 尾部是半行 —— 先隔离检查,不能续写")
    rows = []
    for n, line in enumerate(blob.decode("utf-8").splitlines(), 1):
        try:
            rows.append(json.loads(line))
        except json.JSONDecodeError:
            fail(f"{path.name} 第 {n} 行损坏 —— 先隔离检查")
    return rows


class Writer:
    """追加写 + 每行落盘。"""

    def __init__(self, path):
        self._fh = open(path, "a", encoding="utf-8")

    def __call__(self, row):
        self._fh.write(json.dumps(row, ensure_ascii=False, default=str) + "\n")
        self._fh.flush()
        os.fsync(self._fh.fileno())

    def close(self):
        self._fh.close()


def manifest(config, tasks, library, clients, criteria=None, opinions=None):
    """run.json 的内容。续跑时必须逐字相同。"""
    out = {"config": config.record(), "config_digest": config.digest(),
            "tasks_sha256": data.sha256(json.dumps(tasks, sort_keys=True)),
            "k": len(tasks),
            "cards": library.digest(), "prompts": prompts.digest(),
            "criteria": criteria["digest"] if criteria else None,
            "endpoints": {role: c.endpoint.fingerprint() for role, c in clients.items()}}
    if opinions is not None:
        # 缓存意见的来源与指纹:换了意见文件就是另一份输入,续跑会被拒绝
        out["opinions"] = opinions
    return out


def state(out_dir, tasks):
    """→ (已完成键, 发出后无回执的键)。重复终态、外来键都拒绝。"""
    expected = {_key(t) for t in tasks}
    done = {}
    for row in read_jsonl(out_dir / "results.jsonl"):
        key = _key(row)
        if key not in expected:
            fail(f"results 里有清单外的键 {key}")
        if key in done:
            fail(f"results 里 {key} 有重复终态")
        if row["final_state"] not in FINAL_STATES:
            fail(f"{key} 的终态非法:{row['final_state']!r}")
        done[key] = row
    sent = {_key(e) for e in read_jsonl(out_dir / "events.jsonl") if e["kind"] == "sent"}
    return done, sent - set(done)


class Lock:
    def __init__(self, out_dir):
        self.path = out_dir / ".lock"

    def __enter__(self):
        try:
            fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            fail(f"{self.path} 已存在 —— 一个运行目录只允许一个写入者")
        os.write(fd, str(os.getpid()).encode())
        os.close(fd)
        return self

    def __exit__(self, *_):
        self.path.unlink(missing_ok=True)


async def run(config, tasks, *, load_note, library, clients, strategy, out_dir,
              criteria=None, opinions=None, resolve_unanswered=False, workers=None):
    """跑完清单里剩余的任务,返回终态计数。

    Args:
        tasks: `data.read_tasks` 的行。顺序就是派发顺序。
        load_note: `(doc_key, note_sha256) -> str`,读取时核对哈希。
        clients: 角色 → `client.Client`。
        criteria: `skills.criteria.load` 的结果;开放 S10 时必须给。
        opinions: arbitrate 的缓存意见指纹(来源运行、predictions.csv 的 sha256),进 run.json。
        strategy: `strategies.build(config)`。
        resolve_unanswered: 人工核查过“发出后无回执”的任务后,按登记政策把它们
            统一记为 FAIL(INTERRUPTED)。不会重发。
    """
    out_dir = data.guard_output(out_dir)
    with data.private_files():
        return await _run(config, tasks, load_note=load_note, library=library,
                          clients=clients, strategy=strategy, out_dir=out_dir,
                          criteria=criteria, opinions=opinions,
                          resolve_unanswered=resolve_unanswered, workers=workers)


async def _run(config, tasks, *, load_note, library, clients, strategy, out_dir,
               criteria, opinions, resolve_unanswered, workers):
    expected = manifest(config, tasks, library, clients, criteria, opinions)
    run_json = out_dir / "run.json"
    if run_json.exists():
        if json.loads(run_json.read_text()) != json.loads(json.dumps(expected)):
            fail("run.json 与本次配置或输入不一致 —— 换配置要另起运行号")
    else:
        run_json.write_text(json.dumps(expected, ensure_ascii=False, indent=1) + "\n")
        data.write_tasks(out_dir / "tasks.csv", tasks)

    with Lock(out_dir):
        done, unanswered = state(out_dir, tasks)
        results = Writer(out_dir / "results.jsonl")
        events = Writer(out_dir / "events.jsonl")
        try:
            if unanswered and not resolve_unanswered:
                fail(f"{len(unanswered)} 个任务已发出请求但没有终态,例如 "
                     f"{sorted(unanswered)[:3]} —— 先核查服务记录")
            for key in sorted(unanswered):
                row = next(t for t in tasks if _key(t) == key)
                results(_result(config, row, "FAIL", "INTERRUPTED", None))
                done[key] = True

            pending = [t for t in tasks if _key(t) not in done]
            queue = asyncio.Queue()
            for row in pending:
                queue.put_nowait(row)

            async def worker():
                while not queue.empty():
                    row = queue.get_nowait()
                    results(await _one(config, row, load_note, library, clients,
                                       strategy, events, criteria))

            n = workers or max(1, config.concurrency * 2)
            jobs = [asyncio.create_task(worker()) for _ in range(n)]
            try:
                await asyncio.gather(*jobs)
            except BaseException:
                for job in jobs:
                    job.cancel()
                await asyncio.gather(*jobs, return_exceptions=True)
                raise
        finally:
            results.close()
            events.close()

    done, _ = state(out_dir, tasks)
    if len(done) == len(tasks):
        export(config, tasks, done, out_dir / "predictions.csv")
    counts = {}
    for row in done.values():
        counts[row["final_state"]] = counts.get(row["final_state"], 0) + 1
    return counts


async def _one(config, row, load_note, library, clients, strategy, events, criteria):
    task = TaskInput(doc_key=row["doc_key"], phenotype=row["phenotype"],
                     card=library.read(row["phenotype"]),
                     note=load_note(row["doc_key"], row["note_sha256"]),
                     criteria=(criteria or {}).get("phenotypes", {}).get(row["phenotype"]))
    budget = Budget(config.budget)
    ctx = Context(task, clients, budget, events, skills=config.skills,
                  decoding=config.decoding, prompt_block=config.prompt_block)
    try:
        outcome = await strategy(task, ctx)
        final, reason, detail = outcome.final_state, outcome.reason, outcome.detail
    except BudgetExhausted:
        final, reason, detail = "FAIL", "BUDGET", None
    except ContextExceeded:
        final, reason, detail = "FAIL", "CONTEXT", None
    except ConfigBlocked:
        raise
    return _result(config, row, final, reason, budget, detail)


def _result(config, row, final, reason, budget, detail=None):
    return {"run_id": config.run_id, "doc_key": row["doc_key"],
            "phenotype": row["phenotype"], "note_sha256": row["note_sha256"],
            "final_state": final, "reason": reason, "detail": detail,
            "usage": budget.record() if budget else None}


def export(config, tasks, done, path):
    """predictions.csv:恰好覆盖清单,每键一行,顺序同清单。"""
    with open(path, "w", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=PREDICTION_FIELDS)
        writer.writeheader()
        for row in tasks:
            writer.writerow({"run_id": config.run_id, "split": config.split,
                             "doc_key": row["doc_key"], "phenotype": row["phenotype"],
                             "final_state": done[_key(row)]["final_state"],
                             "note_sha256": row["note_sha256"]})
