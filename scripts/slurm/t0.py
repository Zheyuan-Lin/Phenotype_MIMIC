#!/usr/bin/env python3
"""T0 endpoint check with synthetic text only; writes capabilities.csv for preflight.

    source scripts/slurm/env.sh
    python3 scripts/slurm/t0.py --alias gemma31 --out preflight/capabilities.csv

* identity  the served model matches the configuration and usage is reported
* envelope  a well-formed request returns {"label": 0|1}; the code-fence rate is recorded
* tokenize  /apply-template + /tokenize equals the reply's prompt_tokens
* context   EVO_<ALIAS>_CONTEXT equals the per-slot n_ctx from /props, and head, middle
            and tail markers at half the limit all come back
"""

import argparse
import asyncio
import csv
import datetime
import json
import pathlib
import sys
import urllib.request

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2]))

from evopheno.client import ALIASES, Client, endpoint_from_env      # noqa: E402
from evopheno.core import DataError, parse_label, unfence          # noqa: E402

FIELDS = ("alias", "model", "status", "context_tokens", "tokenize",
          "fence_rate", "usage_reported", "probed_at", "note")

ASK = [{"role": "system", "content": 'Return {"label": 0}. No markdown, no other text.'},
       {"role": "user", "content": "synthetic probe"}]
MARKS = ("HEADMARK7391", "MIDMARK4820", "TAILMARK6157")
# Natural sentences: degenerate filler ("x x x") made medgemma drop the middle marker.
SENTENCE = "The patient was stable overnight and tolerated a regular diet. "
# gpt-oss spends output tokens on reasoning before the answer.
MAX_TOKENS = 1024


def _props(url):
    try:
        with urllib.request.urlopen(url, timeout=30) as r:
            return json.loads(r.read())
    except (OSError, ValueError):
        return None


async def probe(client, out, rounds=5):
    ok = True
    first = await client.send(ASK, max_tokens=MAX_TOKENS, decoding={"temperature": 0.0})
    out["usage_reported"] = "yes" if first.input_tokens is not None else "no"
    if first.error or parse_label(first.text) is None:
        out["note"] += f"; no valid label ({first.error or first.text[:40]!r})"
        ok = False

    fenced = 0
    for _ in range(rounds):
        reply = await client.send(ASK, max_tokens=MAX_TOKENS, decoding={"temperature": 0.0})
        fenced += unfence(reply.text) != (reply.text or "").strip()
    out["fence_rate"] = f"{fenced}/{rounds}"
    counted = first.prompt_tokens_counted
    out["tokenize"] = ("exact" if counted == first.input_tokens
                       else f"mismatch {counted}!={first.input_tokens}")
    ok = ok and out["tokenize"] == "exact"

    served = await asyncio.to_thread(_props, client.endpoint.base_url.rstrip("/") + "/props")
    n_ctx = (served or {}).get("default_generation_settings", {}).get("n_ctx")
    if n_ctx != client.endpoint.context_tokens:
        out["note"] += f"; server n_ctx={n_ctx}, configured {client.endpoint.context_tokens}"
        ok = False

    limit = client.endpoint.context_tokens
    filler = SENTENCE * max(1, limit // 2 // 11)       # about 11 tokens per sentence
    half = len(filler) // 2
    user = f"{MARKS[0]} {filler[:half]} {MARKS[1]} {filler[half:]} {MARKS[2]}"
    reply = await client.send(
        [{"role": "system", "content": "Repeat the three marker tokens you see, space separated."},
         {"role": "user", "content": user}], max_tokens=MAX_TOKENS)
    seen = [m for m in MARKS if m in (reply.text or "")]
    if len(seen) != 3:
        out["note"] += f"; markers lost within the limit: {sorted(set(MARKS) - set(seen))}"
        ok = False
    return ok


def run(alias):
    out = dict.fromkeys(FIELDS, "")
    out.update(alias=alias, probed_at=datetime.date.today().isoformat(), note="")
    try:
        endpoint = endpoint_from_env(alias)
        out.update(model=endpoint.model, context_tokens=str(endpoint.context_tokens or "UNKNOWN"))
        ok = asyncio.run(probe(Client(endpoint, concurrency=1), out))
    except DataError as err:
        out["note"] += f"; {err}"
        ok = False
    out["note"] = out["note"].lstrip("; ")
    out["status"] = "VERIFIED" if ok else "BLOCKED"
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--alias", required=True, choices=ALIASES)
    ap.add_argument("--out", default=None)
    args = ap.parse_args()

    row = run(args.alias)
    print(json.dumps({k: v for k, v in row.items() if v}, indent=1))
    if args.out:
        path = pathlib.Path(args.out)
        path.parent.mkdir(parents=True, exist_ok=True)
        rows = {r["alias"]: r for r in csv.DictReader(open(path))} if path.is_file() else {}
        rows[row["alias"]] = row
        with open(path, "w", newline="") as fh:
            writer = csv.DictWriter(fh, fieldnames=FIELDS, extrasaction="ignore")
            writer.writeheader()
            writer.writerows(rows[a] for a in sorted(rows))
    return 0 if row["status"] == "VERIFIED" else 1


if __name__ == "__main__":
    sys.exit(main())
