#!/usr/bin/env python3
"""BMI LLM 端点实测 —— 只用合成文本,不碰病历。

    source scripts/slurm/env.sh
    python3 scripts/slurm/probe_endpoints.py --out preflight/probe.json
    python3 scripts/slurm/probe_endpoints.py --only gemma4 --skip-concurrency

对每个端点量四件事:

1. props      服务自报的 n_ctx、槽位数、模型别名、默认采样参数
2. api        chat 与 completions 各发一次最小请求:回包里的 model、finish_reason、
              usage、推理字段、是否带代码围栏
3. tokenizer  /apply-template + /tokenize 的计数与服务回执 usage.prompt_tokens 是否一致
4. context    在 n_ctx 边界上下发合成长文:恰好等于、超一 token、超限后服务的行为,
              以及首中尾标记是否仍可见
5. concurrency 1 路与 8 路并发的耗时
"""

import argparse
import concurrent.futures
import json
import os
import pathlib
import time
import urllib.error
import urllib.request

BASE = os.environ.get("EVO_LLM_BASE", "").rstrip("/")
ROUTES = ("gpt-oss-120b", "gemma4", "medgemma-27b", "llama3_70B")
MARKS = ("HEADMARK7391", "MIDMARK4820", "TAILMARK6157")
SENTENCE = "The patient was stable overnight and tolerated a regular diet. "


def call(route, path, body=None, timeout=900):
    url = f"{BASE}/{route}{path}"
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(url, data=data, method="GET" if body is None else "POST",
                                 headers={"Content-Type": "application/json"})
    t0 = time.time()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return {"http": r.status, "json": json.loads(r.read()),
                    "secs": round(time.time() - t0, 2)}
    except urllib.error.HTTPError as e:
        return {"http": e.code, "body": e.read()[:400].decode("utf8", "replace"),
                "secs": round(time.time() - t0, 2)}
    except Exception as e:                                     # noqa: BLE001
        return {"http": None, "error": f"{type(e).__name__}: {e}"[:300],
                "secs": round(time.time() - t0, 2)}


def props(route):
    out = call(route, "/props")
    if out["http"] != 200:
        return out
    p = out["json"]
    gen = p.get("default_generation_settings", {})
    params = gen.get("params", {})
    models = call(route, "/v1/models")
    meta = (models.get("json", {}).get("data") or [{}])[0]
    return {"http": 200, "n_ctx_per_slot": gen.get("n_ctx"), "total_slots": p.get("total_slots"),
            "model_alias": p.get("model_alias"), "model_id": meta.get("id"),
            "n_ctx_train": meta.get("meta", {}).get("n_ctx_train"),
            "server_n_ctx": meta.get("meta", {}).get("n_ctx"),
            "default_temperature": params.get("temperature"),
            "default_top_p": params.get("top_p"), "default_top_k": params.get("top_k"),
            "default_seed": params.get("seed"), "chat_format": params.get("chat_format"),
            "reasoning_format": params.get("reasoning_format")}


def chat(route, model, messages, max_tokens, **extra):
    return call(route, "/v1/chat/completions",
                {"model": model, "messages": messages, "max_tokens": max_tokens,
                 "temperature": 0, **extra})


def summarize(reply, api="chat"):
    if reply["http"] != 200:
        return reply
    j = reply["json"]
    ch = (j.get("choices") or [{}])[0]
    msg = ch.get("message") or {}
    text = msg.get("content") if api == "chat" else ch.get("text")
    return {"http": 200, "secs": reply["secs"], "reply_model": j.get("model"),
            "finish_reason": ch.get("finish_reason"), "usage": j.get("usage"),
            "content": (text or "")[:200],
            "reasoning_chars": len(msg.get("reasoning_content") or ""),
            "message_keys": sorted(msg), "fenced": (text or "").strip().startswith("```"),
            "timings": {k: j.get("timings", {}).get(k) for k in
                        ("prompt_n", "prompt_ms", "predicted_n", "predicted_ms")}}


Z_SYSTEM = ('Return a JSON object with exactly one field: {"label": 0} or {"label": 1}. '
            'Do not include markdown, explanation or any other field.')
Z_USER = json.dumps({"definition": {"phenotype": "hypertension",
                                    "definition_text": "Does the patient have hypertension?"},
                     "note": [{"line": "L0001", "text": "PMH: HTN on lisinopril."}]})


def api(route, model, max_tokens):
    out = {"chat": summarize(chat(route, model, [{"role": "system", "content": Z_SYSTEM},
                                                 {"role": "user", "content": Z_USER}],
                                  max_tokens))}
    out["chat_with_seed"] = summarize(chat(
        route, model, [{"role": "system", "content": Z_SYSTEM},
                       {"role": "user", "content": Z_USER}], max_tokens, seed=1234))
    prompt = f"{Z_SYSTEM}\n\n{Z_USER}\n\nAnswer:"
    out["completions"] = summarize(call(route, "/v1/completions",
                                        {"model": model, "prompt": prompt,
                                         "max_tokens": max_tokens, "temperature": 0}),
                                   api="completions")
    out["wrong_model_name"] = summarize(chat(route, "no-such-model",
                                             [{"role": "user", "content": "say ok"}], 8))
    return out


def count_tokens(route, messages):
    """llama.cpp:/apply-template 渲染真实聊天模板,/tokenize 计数。"""
    tpl = call(route, "/apply-template", {"messages": messages})
    if tpl["http"] != 200:
        return None, {"apply_template": tpl}
    prompt = tpl["json"].get("prompt")
    tok = call(route, "/tokenize", {"content": prompt, "add_special": True})
    if tok["http"] != 200:
        return None, {"tokenize": tok}
    return len(tok["json"]["tokens"]), {"template_chars": len(prompt)}


def filler_messages(n_sentences):
    body = SENTENCE * n_sentences
    half = len(body) // 2
    user = f"{MARKS[0]} {body[:half]} {MARKS[1]} {body[half:]} {MARKS[2]}"
    return [{"role": "system",
             "content": "Repeat the three MARK tokens you can see, space separated. Nothing else."},
            {"role": "user", "content": user}]


def tokenizer_parity(route, model, max_tokens):
    msgs = [{"role": "system", "content": Z_SYSTEM}, {"role": "user", "content": Z_USER}]
    counted, info = count_tokens(route, msgs)
    reply = summarize(chat(route, model, msgs, max_tokens))
    reported = (reply.get("usage") or {}).get("prompt_tokens")
    return {"counted": counted, "reported_prompt_tokens": reported,
            "exact": counted is not None and counted == reported, **info}


def context(route, model, n_ctx, max_tokens):
    """找最长可接受输入:按 /tokenize 计数逼近 n_ctx − max_tokens,再越过它。"""
    out = {"n_ctx": n_ctx, "max_tokens": max_tokens, "points": []}
    per = None
    counted, _ = count_tokens(route, filler_messages(100))
    base, _ = count_tokens(route, filler_messages(0))
    if counted is None or base is None:
        out["note"] = "tokenizer unavailable; cannot place boundary"
        return out
    per = (counted - base) / 100
    out["tokens_per_sentence"] = round(per, 3)
    out["chars_per_token"] = round(len(SENTENCE) / per, 3)

    def sentences_for(target):
        n = max(0, int((target - base) / per))
        # 微调到计数恰好 ≤ target 的最大值
        for _ in range(40):
            c, _ = count_tokens(route, filler_messages(n))
            if c > target:
                n -= 1
            else:
                c2, _ = count_tokens(route, filler_messages(n + 1))
                if c2 > target:
                    return n, c
                n += 1
        return n, count_tokens(route, filler_messages(n))[0]

    limit = n_ctx - max_tokens
    for label, target in (("half", n_ctx // 2), ("at_limit", limit),
                          ("over_by_small", limit + 40), ("over_ctx", n_ctx + 200),
                          ("double_ctx", n_ctx * 2)):
        n, c = sentences_for(target) if label in ("half", "at_limit") else (
            int((target - base) / per) + 1, None)
        if c is None:
            c, _ = count_tokens(route, filler_messages(n))
        r = chat(route, model, filler_messages(n), max_tokens)
        s = summarize(r)
        seen = [m for m in MARKS if m in (s.get("content") or "")] if r["http"] == 200 else []
        out["points"].append({"label": label, "counted_tokens": c,
                              "counted_plus_max_tokens": (c or 0) + max_tokens,
                              "chars": len(filler_messages(n)[1]["content"]),
                              "http": s.get("http"), "secs": s.get("secs"),
                              "finish_reason": s.get("finish_reason"),
                              "prompt_tokens": (s.get("usage") or {}).get("prompt_tokens"),
                              "marks_seen": seen, "error": s.get("body") or s.get("error")})
    return out


def concurrency(route, model, max_tokens, n_sentences=400):
    msgs = filler_messages(n_sentences)
    out = {}
    for width in (1, 8, 16):
        t0 = time.time()
        with concurrent.futures.ThreadPoolExecutor(width) as pool:
            replies = list(pool.map(lambda _: chat(route, model, msgs, max_tokens), range(width)))
        out[f"x{width}"] = {"wall_secs": round(time.time() - t0, 2),
                            "ok": sum(r["http"] == 200 for r in replies),
                            "statuses": sorted({str(r["http"]) for r in replies}),
                            "per_request_secs": sorted(r["secs"] for r in replies)}
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=None)
    ap.add_argument("--only", nargs="*", default=None)
    ap.add_argument("--max-tokens", type=int, default=256)
    ap.add_argument("--skip-context", action="store_true")
    ap.add_argument("--skip-concurrency", action="store_true")
    args = ap.parse_args()
    if not BASE:
        raise SystemExit("EVO_LLM_BASE 未设 —— 先 source scripts/slurm/env.sh")

    report = {"probed_at": time.strftime("%Y-%m-%d %H:%M:%S"), "base": BASE, "endpoints": {}}
    for route in args.only or ROUTES:
        print(f"== {route}", flush=True)
        entry = {"props": props(route)}
        report["endpoints"][route] = entry
        if entry["props"].get("http") != 200:
            print("   down:", entry["props"].get("http"), flush=True)
            continue
        model = entry["props"]["model_id"]
        entry["api"] = api(route, model, args.max_tokens)
        print("   api done", flush=True)
        entry["tokenizer"] = tokenizer_parity(route, model, args.max_tokens)
        print("   tokenizer:", entry["tokenizer"], flush=True)
        if not args.skip_context:
            entry["context"] = context(route, model, entry["props"]["n_ctx_per_slot"],
                                       args.max_tokens)
            for p in entry["context"]["points"]:
                print("   ctx", p["label"], p["counted_tokens"], p["http"],
                      p["finish_reason"], p["marks_seen"], (p["error"] or "")[:80], flush=True)
        if not args.skip_concurrency:
            entry["concurrency"] = concurrency(route, model, 16)
            print("   conc:", {k: v["wall_secs"] for k, v in entry["concurrency"].items()},
                  flush=True)
    text = json.dumps(report, indent=1, ensure_ascii=False)
    if args.out:
        pathlib.Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        pathlib.Path(args.out).write_text(text + "\n")
    print(text)


if __name__ == "__main__":
    main()
