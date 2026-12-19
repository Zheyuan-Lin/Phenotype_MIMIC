#!/usr/bin/env python3
"""T0 · 端点验收 —— 填 `capabilities.csv`,预检据它放行(验收项 Z02、T01、T03)。

    source scripts/slurm/env.sh
    python3 scripts/slurm/t0.py --alias oss120 --out preflight/capabilities.csv

    # 离线自检:用假传输走一遍,确认本脚本自己的判据没写错
    python3 scripts/slurm/t0.py --alias oss120 --self-test

**全程只用合成文本。** 四项探测都不碰病历 —— 端点验收要在真实正文之前完成,
而且 T01 的边界测试本来就需要可控的首中尾标记。

四项:

* `identity` —— 服务回的 `model` 与配置是否一致。不符即阻断配置,不是一次失败。
* `envelope` —— 良构请求能否拿到可解析的回复,以及**回复外面有没有外壳**
  (```json 围栏很常见)。
* `parsing`  —— T03 的注入:合法三标签、多字段、非法标签、非 JSON、空串。
* `context`  —— T01 的首中尾标记:在上下文上下各试一次,看尾标记还在不在。

**标记复述成功不单独证明输入完整**(T01 原文)。所以 `context_limit` 只在服务
自己给出可核实的上限、或尾标记在超限时确实丢失时才写数字;否则写 UNKNOWN,
而预检见 UNKNOWN 就拒 —— 上下文放不下全文时 Z 不能给临床标签。
"""

import argparse
import csv
import json
import os
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[2]))

from evopheno.contract import DataError, fail                      # noqa: E402
from evopheno.runtime.adapters import reply_text, unfence          # noqa: E402
from evopheno.runtime.gateway import (MODEL_ALIASES, Endpoint,     # noqa: E402
                                      Generation, _post)

FIELDS = ("alias", "served_model_id", "api", "status", "context_limit",
          "fence_rate", "finish_reasons", "usage_reported", "parsing",
          "probed_at", "note")

#: T03 的注入用例:(回复体, 期望结果)。期望 `ok` 的只有恰有 label 的那一个。
PARSING_CASES = (
    ('{"label": "POS"}', "ok"),
    ('{"label": "NEG"}', "ok"),
    ('{"label": "UNKNOWN"}', "ok"),
    ('{"label": "FAIL"}', "reject"),
    ('{"label": "POS", "reason": "x"}', "reject"),
    ('{"label": "pos"}', "reject"),
    ('{}', "reject"),
    ('not json', "reject"),
    ('', "reject"),
)


def endpoint_for(alias, *, api=None):
    prefix = f"EVO_{alias.upper()}_"
    need = {k: os.environ.get(prefix + k, "").strip()
            for k in ("MODEL", "ROUTE", "REVISION")}
    absent = [prefix + k for k, v in need.items() if not v]
    if absent:
        fail(f"缺环境变量 {absent} —— 先 source scripts/slurm/env.sh")
    hosts = tuple(h for h in os.environ.get("EVO_ALLOWED_HOSTS", "").split(",") if h)
    if not hosts:
        fail("EVO_ALLOWED_HOSTS 未设 —— 空白名单等于不设限")
    return Endpoint(alias=alias, served_model_id=need["MODEL"],
                    base_url=need["ROUTE"],
                    api=api or os.environ.get(prefix + "API", "chat") or "chat",
                    adapter_mode="json_action",
                    service_revision=need["REVISION"], allowed_hosts=hosts)


def ask(endpoint, transport, system, user, *, max_tokens=64, timeout=120):
    """发一次最小请求。**不经调度器,也不记预算** —— T0 不是一次任务。"""
    from evopheno.runtime import adapters
    body = {**adapters.render(endpoint.api, system, user),
            "model": endpoint.served_model_id, "max_tokens": max_tokens,
            "temperature": 0.0}
    reply = transport(endpoint.check_destination(endpoint.url), body, timeout)
    text, reasoning = reply_text(reply, endpoint.api)
    choice = (reply.get("choices") or [{}])[0] or {}
    return {"model": reply.get("model"), "text": text, "reasoning": reasoning,
            "finish_reason": choice.get("finish_reason"),
            "usage": reply.get("usage") or {}}


# ------------------------------------------------------------------ 四项探测

Z_SYSTEM = ("Return a JSON object with exactly one field: label. "
            "Its value is POS, NEG or UNKNOWN. No markdown, no commentary.")


def probe_identity(endpoint, transport, out):
    got = ask(endpoint, transport, Z_SYSTEM, '{"lines": [], "ask": "say NEG"}')
    out["served_model_id"] = got["model"] or "(服务未回 model 字段)"
    if got["model"] and got["model"] != endpoint.served_model_id:
        out["note"] = (f"服务回的模型 ID 是 {got['model']!r},配置是 "
                       f"{endpoint.served_model_id!r} —— 改 EVO_{endpoint.alias.upper()}"
                       "_MODEL 与服务一致,否则每个请求都会阻断配置")
        return False
    out["usage_reported"] = "yes" if got["usage"].get("prompt_tokens") else "no"
    out["finish_reasons"] = str(got["finish_reason"])
    return True


def probe_envelope(endpoint, transport, out, *, rounds=5):
    """同一个问题问几次,看回复**外面**有没有围栏 —— 这是整轮成败的一个开关。"""
    fenced = 0
    for _ in range(rounds):
        got = ask(endpoint, transport, Z_SYSTEM, '{"lines": [], "ask": "say NEG"}')
        _, was_fenced = unfence(got["text"])
        fenced += int(was_fenced)
    out["fence_rate"] = f"{fenced}/{rounds}"
    return True


def probe_parsing(endpoint, transport, out):
    """T03 **不发请求** —— 注入的是回复,查的是解析 + 校验这条**组合**路径。

    只测 `parse_action` 是测错了层:它只管形状,标签取值由 `validate_label` 判,
    于是 `{"label":"FAIL"}` 在解析那一层是"合法形状"、到校验才被拒。
    T03 要的是系统的行为,所以判据必须落在**终态**上(2026-12-19 的 T0 自检抓到)。
    """
    from evopheno.runtime.adapters import parse_action
    from evopheno.skills import prompts
    from evopheno.skills.validate import submit_label
    allowed = prompts.ALLOWED_ACTIONS["zeroshot"]
    bad = []
    for text, want in PARSING_CASES:
        action, _ = parse_action(text, "json_action", allowed)
        if action is None:
            got = "reject"
        else:
            result = submit_label(action["args"], request_coverage="FULL")
            got = "reject" if result["error_code"] else "ok"
        if got != want:
            bad.append(f"{text!r}→{got}")
    out["parsing"] = "pass" if not bad else f"FAIL {bad}"
    return not bad


def probe_context(endpoint, transport, out, *, limit_hint):
    """T01 首中尾标记。**标记复述成功不单独证明输入完整。**"""
    if not limit_hint:
        out["context_limit"] = "UNKNOWN"
        out["note"] = (out.get("note") or "") + \
            "未给 --context-hint,无法在边界上下各试一次 —— context_limit 留 UNKNOWN,预检会拒"
        return False
    marks = ("HEADMARK7391", "MIDMARK4820", "TAILMARK6157")
    system = "Repeat the three marker tokens you can see, separated by spaces."
    for name, size in (("under", int(limit_hint * 0.5)),
                       ("over", int(limit_hint * 2))):
        filler = "x " * max(1, (size * 4 - 200) // 2)
        half = len(filler) // 2
        user = marks[0] + " " + filler[:half] + " " + marks[1] + " " + \
            filler[half:] + " " + marks[2]
        got = ask(endpoint, transport, system, user, max_tokens=64)
        seen = [m for m in marks if m in (got["text"] or "")]
        out[f"marks_{name}"] = "".join("1" if m in seen else "0" for m in marks)
        if name == "under" and len(seen) != 3:
            out["note"] = (out.get("note") or "") + \
                f"; 上限之内就丢了标记({out['marks_under']}) —— 不是截断问题,先查模板"
            out["context_limit"] = "UNKNOWN"
            return False
        if name == "over" and len(seen) == 3:
            out["note"] = (out.get("note") or "") + \
                "; 超限两倍仍复述出尾标记 —— 服务可能静默接受或复述来自提示回显," \
                "按 T01「不能单独证明输入完整」留 UNKNOWN"
            out["context_limit"] = "UNKNOWN"
            return False
    out["context_limit"] = str(limit_hint)
    return True


PROBES = (("identity", probe_identity), ("envelope", probe_envelope),
          ("parsing", probe_parsing))


def run(alias, transport, *, limit_hint):
    out = dict.fromkeys(FIELDS, "")
    out.update(alias=alias, probed_at=__import__("datetime").date.today().isoformat())
    endpoint = endpoint_for(alias)
    out["api"] = endpoint.api
    ok = True
    for name, probe in PROBES:
        ok = probe(endpoint, transport, out) and ok
    ok = probe_context(endpoint, transport, out, limit_hint=limit_hint) and ok
    out["status"] = "VERIFIED" if ok else "BLOCKED"
    return out


# ------------------------------------------------------------------ 离线自检

def self_test(alias, limit_hint):
    """用假传输走一遍,确认判据本身没写反。不触网、不碰病历。"""
    import re as _re

    def fake(url, body, timeout):
        text = body.get("prompt") or body["messages"][-1]["content"]
        if "Repeat the three marker" in (body.get("messages") or [{}])[0].get(
                "content", "") or "Repeat the three marker" in text:
            marks = _re.findall(r"(?:HEAD|MID|TAIL)MARK\d+", text)
            # 假服务:输入超过 limit_hint*4 字节就丢尾部
            if len(text) > limit_hint * 4:
                marks = [m for m in marks if not m.startswith("TAIL")]
            answer = " ".join(marks)
        else:
            answer = json.dumps({"label": "NEG"})
        return {"model": body["model"],
                "choices": [{"message": {"content": answer},
                             "finish_reason": "stop"},],
                "usage": {"prompt_tokens": 10, "completion_tokens": 3}}
    return run(alias, fake, limit_hint=limit_hint)


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--alias", required=True, choices=sorted(MODEL_ALIASES))
    ap.add_argument("--out", default=None, help="capabilities.csv 路径(追加/覆盖该行)")
    ap.add_argument("--context-hint", type=int, default=None,
                    help="服务声明的上下文上限(token)。不给就在 context_limit 留 UNKNOWN")
    ap.add_argument("--self-test", action="store_true",
                    help="用假传输自检判据,不触网")
    args = ap.parse_args()

    try:
        if args.self_test:
            os.environ.setdefault(f"EVO_{args.alias.upper()}_MODEL", "self-test")
            os.environ.setdefault(f"EVO_{args.alias.upper()}_ROUTE",
                                  "http://localhost/self-test")
            os.environ.setdefault(f"EVO_{args.alias.upper()}_REVISION", "self-test")
            os.environ.setdefault("EVO_ALLOWED_HOSTS", "localhost")
            row = self_test(args.alias, args.context_hint or 8192)
        else:
            row = run(args.alias, _post, limit_hint=args.context_hint)
    except DataError as err:
        print(f"拒绝:{err}", file=sys.stderr)
        return 1

    print(json.dumps({k: v for k, v in row.items() if v}, ensure_ascii=False,
                     indent=1))
    if args.out:
        path = pathlib.Path(args.out)
        path.parent.mkdir(parents=True, exist_ok=True)
        rows = {}
        if path.is_file():
            rows = {r["alias"]: r for r in csv.DictReader(open(path))}
        rows[row["alias"]] = {k: row.get(k, "") for k in FIELDS}
        with open(path, "w", newline="") as fh:
            writer = csv.DictWriter(fh, fieldnames=FIELDS)
            writer.writeheader()
            writer.writerows(rows[a] for a in sorted(rows))
        print(f"→ {path}")
    return 0 if row["status"] == "VERIFIED" else 1


if __name__ == "__main__":
    sys.exit(main())
