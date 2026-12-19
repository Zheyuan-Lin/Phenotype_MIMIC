"""纵向切片 —— README 的「第一条纵向测试」:用模拟网关走 D 与 V0。

读 `examples/trace.json`,三个场景覆盖同一任务两条路径、首次引文错误后的修正、
五字段投影和失败分支。**没有任何一步需要真实患者或真实服务。**

夹具的事件词汇 `send / tool / reject / system_failure` 是示意顺序,不是生产事件;
这里的模拟网关按场景逐条回放成真实动作。§09 A02 允许「缺省测试字段只在测试
适配器补入」,所以映射只在本文件里,生产校验不放宽。
"""

import json

import pytest

import fixture_path
from evopheno import DataError, Library, Scheduler, build, make_card
from evopheno.scoring.manifest import projection
from evopheno.runtime.budget import Budget
from evopheno.runtime.gateway import Endpoint, Gateway, Generation
from evopheno.runtime.loop import run_agent, run_direct

TRACE = next((p for p in (
    fixture_path.ROOT / "docs" / "EvoPheno_Design_v1.1" / "examples" / "trace.json",
    fixture_path.ROOT / "tests" / "fixtures" / "examples" / "trace.json")
    if p.is_file()), None)
if TRACE is None:
    pytest.skip("找不到 examples/trace.json(docs/ 已被 gitignore)",
                allow_module_level=True)

T = json.loads(TRACE.read_text())
SCENARIOS = {s["expected"]["projection"]["run_id"]: s for s in T["scenarios"]}
HOSTS = ("llm1.priv.bmi.emory.edu",)
BASE = "http://llm1.priv.bmi.emory.edu:8000/gpt-oss-120b"


# ------------------------------------------------------------ 测试脚手架

def card():
    return make_card(phenotype=T["task"]["phenotype"],
                     definition_text=T["definition"],
                     inclusion="documented prior event",
                     exclusion="active event alone is not history",
                     time_window="before this admission",
                     no_mention="NEG", source="synthetic", revision="trace-v1.1")


def scheduler(run_id):
    doc, pheno = T["task"]["doc_key"], T["task"]["phenotype"]
    manifest = build(
        scope=(pheno,), tasks=[(doc, pheno, "ENABLED")],
        patient_of={doc: "pat-demo"}, reference={(doc, pheno): 1},
        meta=dict(dataset_version="trace", split="synthetic",
                  reference_sha256="synthetic", baseline_run_id="D",
                  candidate_run_id=run_id if run_id != "D" else "V0",
                  scoring_version="EvoPheno-v1.1"))
    return Scheduler(projection(manifest), Library([card()]), run_id)


def endpoint(**over):
    args = dict(alias="oss120", served_model_id="gpt-oss-120b", base_url=BASE,
                api="chat", adapter_mode="json_action", service_revision="r1",
                allowed_hosts=HOSTS)
    args.update(over)
    return Endpoint(**args)


class Replayer:
    """按脚本依次回复。每条是 (动作或提案, finish_reason)。"""

    def __init__(self, script):
        self.script = list(script)
        self.sent = []

    def __call__(self, url, payload, timeout):
        self.sent.append({"url": url, "payload": payload})
        if not self.script:
            raise AssertionError("脚本已空,执行器还在发请求")
        content, finish = self.script.pop(0)
        return {"model": "gpt-oss-120b",
                "choices": [{"message": {"content": json.dumps(content)},
                             "finish_reason": finish}],
                "usage": {"prompt_tokens": 100, "completion_tokens": 20}}


def gateway(script, run_id, **over):
    replay = Replayer(script)
    return Gateway(endpoint(**over),
                   Generation(temperature=0.0, max_output_tokens=256,
                              supports=("temperature", "max_output_tokens")),
                   run_id=run_id, transport=replay), replay


def budget(**over):
    args = dict(model_requests=8, tool_steps=12, input_tokens=100000,
                output_tokens=20000)
    args.update(over)
    return Budget(**args)


def workspace(sched, lease, allowance):
    return sched.workspace(lease, T["raw"], allowance)


# ----------------------------------------------------------- 三个场景

def test_scenario_direct_matches_fixture():
    """场景一 · D:一次发送,一行终态 POS。"""
    want = SCENARIOS["D"]["expected"]
    sched = scheduler("D")
    lease = sched.claim(("demo01", "vte_past"))
    allowance = budget()
    gw, replay = gateway([(T["valid_proposal"], "stop")], "D")
    with workspace(sched, lease, allowance) as ws:
        state, _ = run_direct(ws, gw, allowance, sched, ("demo01", "vte_past"))

    assert state == want["projection"]["final_state"] == "POS"
    assert len(replay.sent) == want["actual_requests"] == 1
    assert len(sched.predictions()) == want["terminal_rows"] == 1
    assert sched.predictions()[0] == want["projection"]
    assert sched.audit_rows()[0]["stop_reason"] == want["reason"]


def test_scenario_agent_repairs_a_bad_quote():
    """场景二 · V0:搜索、回读、错引文被拒、修正后 POS。4 次发送、2 次工具。"""
    want = SCENARIOS["V0"]["expected"]
    sched = scheduler("V0")
    lease = sched.claim(("demo01", "vte_past"))
    allowance = budget()
    gw, replay = gateway([
        ({"action": "search_note", "args": {"queries": ["DVT"]}}, "stop"),
        ({"action": "read_context", "args": {"anchor": "L0001", "radius": 1}}, "stop"),
        ({"action": "submit", "args": T["bad_proposal"]}, "stop"),
        ({"action": "submit", "args": T["valid_proposal"]}, "stop"),
    ], "V0")
    with workspace(sched, lease, allowance) as ws:
        state, _ = run_agent(ws, gw, allowance, sched, ("demo01", "vte_past"))
        spans = ws.spans()

    assert state == want["projection"]["final_state"] == "POS"
    assert len(replay.sent) == want["actual_requests"] == 4
    assert len(sched.predictions()) == want["terminal_rows"] == 1
    assert sched.predictions()[0] == want["projection"]
    assert sched.audit_rows()[0]["stop_reason"] == want["reason"]
    assert spans["retrieved"] and spans["included"] and spans["verified"]


def test_scenario_agent_without_repair_fails_with_the_contract_code():
    """场景三 · V0-no-repair:1 次发送,终态 FAIL,原因 BAD_QUOTE。

    **合同错误能出表** —— 不改记成 TIMEOUT、不转 UNKNOWN、不删行(§02.2)。
    """
    want = SCENARIOS["V0-no-repair"]["expected"]
    sched = scheduler("V0-no-repair")
    lease = sched.claim(("demo01", "vte_past"))
    allowance = budget()
    gw, replay = gateway([({"action": "submit", "args": T["bad_proposal"]}, "stop")],
                         "V0-no-repair")
    with workspace(sched, lease, allowance) as ws:
        state, _ = run_agent(ws, gw, allowance, sched, ("demo01", "vte_past"),
                             repair_attempts=0)

    assert state == want["projection"]["final_state"] == "FAIL"
    assert len(replay.sent) == want["actual_requests"] == 1
    assert len(sched.predictions()) == want["terminal_rows"] == 1
    assert sched.predictions()[0] == want["projection"]
    assert sched.audit_rows()[0]["stop_reason"] == want["reason"] == "BAD_QUOTE"


def test_both_arms_differ_only_by_run_id():
    """D 与 V0 在同一任务上各一行终态,五字段投影只差 run_id(§07.1)。"""
    rows = {}
    for run_id, script in (("D", [(T["valid_proposal"], "stop")]),
                           ("V0", [({"action": "submit",
                                     "args": T["valid_proposal"]}, "stop")])):
        sched = scheduler(run_id)
        lease = sched.claim(("demo01", "vte_past"))
        allowance = budget()
        gw, _ = gateway(script, run_id)
        runner = run_direct if run_id == "D" else run_agent
        with workspace(sched, lease, allowance) as ws:
            runner(ws, gw, allowance, sched, ("demo01", "vte_past"))
        rows[run_id] = sched.predictions()[0]
    assert rows["D"].pop("run_id") == "D"
    assert rows["V0"].pop("run_id") == "V0"
    assert rows["D"] == rows["V0"]


# --------------------------------------------------------------- 边界

def test_gateway_refuses_a_host_outside_the_allowlist():
    with pytest.raises(DataError, match="不在白名单"):
        endpoint(base_url="http://evil.example.com:8000/x")


def test_served_model_drift_blocks_the_configuration():
    """服务返回的模型 ID 与配置不符 —— 阻断配置,不是记一次失败(§04.4)。"""
    sched = scheduler("D")
    lease = sched.claim(("demo01", "vte_past"))
    allowance = budget()

    def drifted(url, payload, timeout):
        return {"model": "something-else",
                "choices": [{"message": {"content": json.dumps(T["valid_proposal"])},
                             "finish_reason": "stop"}], "usage": {}}

    gw = Gateway(endpoint(), Generation(supports=("temperature",)),
                 run_id="D", transport=drifted)
    with workspace(sched, lease, allowance) as ws:
        with pytest.raises(DataError, match="服务 ID 漂移"):
            run_direct(ws, gw, allowance, sched, ("demo01", "vte_past"))


def test_truncated_output_becomes_context_loss_not_a_label():
    """finish_reason=length -> CONTEXT_LOSS,**不转 UNKNOWN**(§04.4)。"""
    sched = scheduler("D")
    lease = sched.claim(("demo01", "vte_past"))
    allowance = budget()
    gw, _ = gateway([(T["valid_proposal"], "length")], "D")
    with workspace(sched, lease, allowance) as ws:
        state, receipt = run_direct(ws, gw, allowance, sched,
                                    ("demo01", "vte_past"))
    assert state == "FAIL"
    assert receipt["error_code"] == "CONTEXT_LOSS"
    assert sched.audit_rows()[0]["stop_reason"] == "CONTEXT_LOSS"


def test_one_action_per_turn():
    """每回合一个动作,多个返回可修复协议错误(§04.2)。"""
    from evopheno.runtime.adapters import parse_action
    allowed = ("submit", "read_note")
    one = json.dumps({"action": "read_note", "args": {}})
    assert parse_action(one, "json_action", allowed)[0]["action"] == "read_note"
    assert parse_action(one + one, "json_action", allowed) == (None, "SCHEMA")
    assert parse_action("no json here", "json_action", allowed) == (None, "SCHEMA")
    assert parse_action(json.dumps({"action": "review", "args": {}}),
                        "json_action", allowed) == (None, "SCHEMA")


def test_direct_arm_cannot_use_tools():
    """D 的可用动作只有 submit —— 它请求工具就是协议错误(§05.2)。"""
    from evopheno.runtime.adapters import parse_action
    from evopheno.skills import prompts
    tool_call = json.dumps({"action": "search_note", "args": {"queries": ["x"]}})
    assert parse_action(tool_call, "json_action",
                        prompts.ALLOWED_ACTIONS["direct"]) == (None, "SCHEMA")


def test_no_patient_or_gold_reaches_the_model():
    """发给模型的消息不含患者键、参考或分区(§04.2)。"""
    sched = scheduler("D")
    lease = sched.claim(("demo01", "vte_past"))
    allowance = budget()
    gw, replay = gateway([(T["valid_proposal"], "stop")], "D")
    with workspace(sched, lease, allowance) as ws:
        run_direct(ws, gw, allowance, sched, ("demo01", "vte_past"))
    blob = json.dumps(replay.sent, ensure_ascii=False)
    for leaked in ("pat-demo", "patient_key", "gold", "reference_sha256",
                   "synthetic\",", "baseline_run_id"):
        assert leaked not in blob, f"发送内容里出现了 {leaked}"
