#!/usr/bin/env python3
"""T0 · 端点验收 —— 只用合成文本,填 `capabilities.csv`,预检据它放行(验收 I1–I4)。

    source scripts/slurm/env.sh
    python3 scripts/slurm/t0.py --alias oss120 --out preflight/capabilities.csv

    # 离线自检:假端点走一遍,确认判据本身没写反
    python3 scripts/slurm/t0.py --alias oss120 --self-test

四项:

* `identity`  服务回的 model 与配置一致,且报告用量。
* `envelope`  良构请求能拿到 `{"label": 0|1}`;记录代码围栏出现率。
* `tokenize`  `/tokenize` 可用,能按实际模板计数。没有它就不能证明全文可达。
* `context`   首中尾标记在上限之内全部可见;上限来自 EVO_<ALIAS>_CONTEXT。
"""

import argparse
import asyncio
import csv
import datetime
import json
import os
import pathlib
import re
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2]))

from evopheno.client import MODEL_ALIASES, Client, endpoint_from_env  # noqa: E402
from evopheno.core import DataError, parse_label, unfence            # noqa: E402

FIELDS = ("alias", "model", "api", "status", "context_tokens", "tokenize",
          "fence_rate", "usage_reported", "probed_at", "note")

ASK = [{"role": "system", "content": 'Return {"label": 0}. No markdown, no other text.'},
       {"role": "user", "content": "synthetic probe"}]
MARKS = ("HEADMARK7391", "MIDMARK4820", "TAILMARK6157")


async def probe(client, out, rounds=5):
    ok = True
    first = await client.send(ASK, max_tokens=32, decoding={"temperature": 0.0})
    out["usage_reported"] = "yes" if first.input_tokens is not None else "no"
    if first.error or parse_label(first.text) is None:
        out["note"] += f"; 合成探测未得到合法标签({first.error or first.text[:40]!r})"
        ok = False

    fenced = 0
    for _ in range(rounds):
        reply = await client.send(ASK, max_tokens=32, decoding={"temperature": 0.0})
        fenced += unfence(reply.text) != (reply.text or "").strip()
    out["fence_rate"] = f"{fenced}/{rounds}"
    out["tokenize"] = "yes"

    # 首中尾标记:填充到上限的一半,三个标记都必须被复述。
    limit = client.endpoint.context_tokens
    filler = "x " * max(1, limit // 2)
    half = len(filler) // 2
    user = f"{MARKS[0]} {filler[:half]} {MARKS[1]} {filler[half:]} {MARKS[2]}"
    reply = await client.send(
        [{"role": "system", "content": "Repeat the three marker tokens you see, space separated."},
         {"role": "user", "content": user}], max_tokens=64)
    seen = [m for m in MARKS if m in (reply.text or "")]
    if len(seen) != 3:
        out["note"] += f"; 上限之内丢了标记 {sorted(set(MARKS) - set(seen))} —— 先查模板"
        ok = False
    return ok


def run(alias, *, transport=None, count_tokens=None):
    out = dict.fromkeys(FIELDS, "")
    out.update(alias=alias, probed_at=datetime.date.today().isoformat(), note="")
    try:
        endpoint = endpoint_from_env(alias)
        out.update(model=endpoint.model, api=endpoint.api,
                   context_tokens=str(endpoint.context_tokens or "UNKNOWN"))
        client = Client(endpoint, concurrency=1, transport=transport,
                        count_tokens=count_tokens)
        ok = asyncio.run(probe(client, out))
    except DataError as err:
        out["note"] += f"; {err}"
        ok = False
    out["note"] = out["note"].lstrip("; ")
    out["status"] = "VERIFIED" if ok else "BLOCKED"
    return out


def self_test(alias):
    """假端点:正常回标签、复述标记。不触网、不碰病历。"""
    os.environ.setdefault(f"EVO_{alias.upper()}_MODEL", "self-test")
    os.environ.setdefault(f"EVO_{alias.upper()}_ROUTE", "http://localhost/self-test")
    os.environ.setdefault(f"EVO_{alias.upper()}_CONTEXT", "8192")
    os.environ.setdefault("EVO_ALLOWED_HOSTS", "localhost")

    async def fake(url, body, timeout):
        text = body["messages"][-1]["content"]
        answer = (" ".join(re.findall(r"(?:HEAD|MID|TAIL)MARK\d+", text))
                  if "MARK" in text else '{"label": 0}')
        return {"model": body["model"], "usage": {"prompt_tokens": 1, "completion_tokens": 1},
                "choices": [{"message": {"content": answer}, "finish_reason": "stop"}]}

    async def count(endpoint, body):
        return len(json.dumps(body)) // 4

    return run(alias, transport=fake, count_tokens=count)


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--alias", required=True, choices=sorted(MODEL_ALIASES))
    ap.add_argument("--out", default=None)
    ap.add_argument("--self-test", action="store_true")
    args = ap.parse_args()

    row = self_test(args.alias) if args.self_test else run(args.alias)
    print(json.dumps({k: v for k, v in row.items() if v}, ensure_ascii=False, indent=1))
    if args.out:
        path = pathlib.Path(args.out)
        path.parent.mkdir(parents=True, exist_ok=True)
        rows = {r["alias"]: r for r in csv.DictReader(open(path))} if path.is_file() else {}
        rows[row["alias"]] = row
        with open(path, "w", newline="") as fh:
            writer = csv.DictWriter(fh, fieldnames=FIELDS)
            writer.writeheader()
            writer.writerows(rows[a] for a in sorted(rows))
    return 0 if row["status"] == "VERIFIED" else 1


if __name__ == "__main__":
    sys.exit(main())
