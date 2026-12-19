"""v1.1 边界探针 —— 取自 2026-12-18 的离线复跑审查,原样收进仓库。

审查用这 36 项打中了六个 P0 区:输入完整性、长文、终态行、计费、所有权、目的地。
全部用注入的离线传输,不碰端点也不碰病历。**断言失败就是发现,不标 xfail。**

只改了导入路径(审查包把 Scheduler 等摊在顶层,这里按子包导)与 manifest 构造
(审查用的是它自己重建的 build;这里直接给 Scheduler 同形状的合成清单)。
科学断言一字未动。
"""

import json
import threading
import urllib.error
from concurrent.futures import ThreadPoolExecutor
import pytest
from evopheno import DataError, Library, Scheduler, Workspace, make_card
from evopheno.runtime.budget import Budget
from evopheno.runtime import adapters, ledger
from evopheno.runtime.gateway import Endpoint, Gateway, Generation
from evopheno.runtime.loop import run_agent, run_direct
from evopheno.skills import prompts, text
from evopheno.skills.validate import validate

KEY = ("demo", "vte_past")
RAW = "Prior DVT.\nOther history."
ABS = dict(label="NEG", basis="NO_MENTION", evidence=[])
POS = dict(label="POS", basis="SUPPORT", evidence=[dict(unit="L0001", quote="Prior DVT.")])
CARD = dict(phenotype=KEY[1],definition_text="Identify prior DVT.",
            inclusion="documented history", exclusion="current alone",
            time_window="prior", no_mention="NEG", source="synthetic", revision="1")

def act(name, **args):
    return {"action":name, "args":args}

def budget(**kw):
    return Budget(**dict(dict(model_requests=8, input_tokens=50000, output_tokens=4096,
                              concurrent_requests=1, tool_steps=10, child_depth=1), **kw))

def scheduler(raw=RAW, run="V0"):
    # No manifest.build dependency. Frozen bytes for each synthetic document.
    m = dict(scope=(KEY[1],), keys=frozenset([KEY]), k=1,
             note_sha256={KEY[0]:text.digest(raw)}, meta=dict(split="synthetic",
             candidate_run_id="V0", baseline_run_id="D"))
    return Scheduler(m, Library([make_card(**CARD)]), run)

def reply(action, **changes):
    body=dict(model="fake",choices=[dict(message=dict(content=json.dumps(action)),finish_reason="stop")],
              usage=dict(prompt_tokens=100,completion_tokens=15))
    return {**body, **changes}

def gateway(script, run="V0", mode="json_action"):
    sent=[]
    def offline(url, payload, timeout):
        sent.append(payload)
        r = script.pop(0)
        if isinstance(r, BaseException):
            raise r
        return r
    e=Endpoint(alias="oss120",served_model_id="fake",base_url="https://mock.invalid",
               api="chat",adapter_mode=mode,service_revision="test",allowed_hosts=("mock.invalid",))
    gw=Gateway(e,Generation(max_output_tokens=128,supports=("max_output_tokens",)),
               run_id=run,transport=offline)
    return gw,sent

def run_case(script,raw=RAW,run="V0",caps=None,**options):
    sched=scheduler(raw,run)
    b=budget(**(caps or {}))
    gw,sent=gateway(script,run)
    with sched.workspace(sched.claim(KEY),raw,b) as ws:
        runner=run_direct if run=="D" else run_agent
        runner(ws,gw,b,sched,KEY,**options)
        view=ws.spans()
    return sched.audit_rows()[0],sent,view,gw.receipts

def test_positive_control_direct():
    row,sent,_,_=run_case([reply(POS)],run="D")
    assert row["final_state"]=="POS" and len(sent)==1

def test_negative_control_partial_absence():
    assert validate(ABS, RAW, ["L0001"], "NEG", verified_ids=["L0001"])[1]=="PARTIAL_ABSENCE"

def test_no_verification_on_timeout():
    row,_,view,_=run_case([urllib.error.URLError("timeout")],run="D")
    assert row["stop_reason"]=="TIMEOUT" and view["verified"]==[]

def test_unknown_finish_no_unverified_negative():
    r=reply(ABS, usage={})
    r["choices"][0]["finish_reason"]=None
    row,_,_,_=run_case([r],raw="Stable.",run="D")
    assert row["final_state"]!="NEG",row

def test_citations_require_verified():
    assert validate(POS, RAW, ["L0001"], "NEG",verified_ids=[])[0]!="POS"

def test_real_receipt_has_input_spans():
    _,_,_,receipts=run_case([reply(POS)],run="D")
    assert receipts[0]["input_spans"]

def test_long_note_second_page_receipted():
    raw="\n".join(["Routine."]*40+["Tail sentinel."])
    row,sent,view,receipts=run_case([reply(act("read_note",cursor="L0040")),
                 reply(act("submit",**ABS))],raw=raw,repair_attempts=0)
    assert "Tail sentinel." in json.dumps(sent[1])
    # Either record verified spans or identify unresolved input integrity.
    assert "L0041" in view["verified"] or row["stop_reason"]=="CONTEXT_LOSS", (view,row)

def test_long_note_tool_text_remains_available_at_submission():
    raw="\n".join(["Routine."]*40+["Unique tail."])
    _,sent,_,_=run_case([reply(act("read_note",cursor="L0040")),
        reply(act("search_note",queries=["Routine"])),
        reply(act("submit",label="POS",basis="SUPPORT",
                  evidence=[dict(unit="L0041",quote="Unique tail.")]))],raw=raw)
    assert "Unique tail." in json.dumps(sent[1])
    # The line ID alone cannot be used to re-check what it said.
    assert "Unique tail." in json.dumps(sent[2])

def test_failed_reservation_is_atomic():
    b=budget()
    before=b.remaining()
    with pytest.raises(DataError):
        with b.reserve(1,input_tokens=15,output_tokens=99999):
            pytest.fail("must not reach transport")
    assert b.remaining()==before

def test_unknown_settlement_keeps_token_reserve():
    b=budget()
    with b.reserve(1,input_tokens=10,output_tokens=20):
        pass
    assert (b.reserved["input_tokens"],b.reserved["output_tokens"])==(10,20)

def test_repeated_settlement_not_double_charged():
    b=budget()
    with b.reserve(1,input_tokens=100,output_tokens=30) as ticket:
        ticket.settle(input_tokens=60,output_tokens=12)
        try: ticket.settle(input_tokens=60,output_tokens=12)
        except DataError: pass
    assert b.used["input_tokens"]==60 and b.used["output_tokens"]==12

def test_token_limit_before_dispatch():
    gw,sent=gateway([reply(act("submit",**POS))])
    b=budget(input_tokens=1,output_tokens=1)
    try:
        gw.send(task_key=KEY,system="System text",user=RAW,allowed_actions=("submit",),budget=b)
    except DataError: pass
    assert not sent and min(b.remaining().values())>=0, (len(sent),b.remaining())

def test_request_exhaustion_produces_terminal():
    row,sent,_,_=run_case([reply(act("search_note",queries=["DVT"]))],caps={"model_requests":1})
    assert len(sent)==1 and (row["final_state"],row["stop_reason"])==("FAIL","BUDGET")

def test_timeout_count_in_audit():
    row,sent,_,_=run_case([urllib.error.URLError("timeout")],run="D")
    assert row["budget_used"]["model_requests"]==len(sent)==1

def test_raw_timeout_produces_terminal():
    row,_,_,_=run_case([TimeoutError("read timed out")],run="D")
    assert row["stop_reason"]=="TIMEOUT"

def test_auth_failure_blocks_config():
    with pytest.raises(DataError):
        run_case([urllib.error.HTTPError("https://mock.invalid",401,"denied",{},None)],run="D")

def test_malformed_usage_is_not_complete():
    _,_,_,receipts=run_case([reply(POS,usage={})],run="D")
    assert receipts[0]["usage"]["complete"] is False

def test_foreign_lease():
    a,b=scheduler(),scheduler()
    foreign=a.claim(KEY)
    b.claim(KEY)
    with pytest.raises(DataError):
        b.commit(foreign,"FAIL",reason="TIMEOUT")

def test_cannot_reinject_budget():
    s=scheduler()
    l=s.claim(KEY)
    old=s.budget(l,tool_steps=0)
    try:
        with s.workspace(l,RAW,budget()) as w:
            w.read_note()
    except DataError: return
    pytest.fail(f"fresh budget used despite registered cap {old.caps['tool_steps']}")

def test_audit_stable_after_terminal():
    s=scheduler()
    lease=s.claim(KEY)
    with s.workspace(lease,RAW,budget()) as ws:
        ws.read_note()
        ws.confirm_sent(["L0001","L0002"],truncated=False)
        ws.submit(POS)
        s.commit(lease,"POS")
        snapshot=s.audit_rows()
        try:
            ws.submit(dict(POS,evidence=[dict(unit="L0001",quote="DVT")]))
        except DataError: pass
        assert s.audit_rows()==snapshot

def test_two_workspace_issuances_interleaved(monkeypatch):
    s=scheduler()
    lease=s.claim(KEY)
    # Force overlap after the admission check using an existing dependency.
    # Timeout handles a future implementation that serializes entry.
    gate=threading.Barrier(2,timeout=1.5)
    old=Library.read
    def pause(self,p):
        try: gate.wait()
        except threading.BrokenBarrierError: pass
        return old(self,p)
    monkeypatch.setattr(Library,"read",pause)
    def issue(_):
        try:
            with s.workspace(lease,RAW,budget()): return 1
        except DataError: return 0
    with ThreadPoolExecutor(2) as pool:
        assert sum(pool.map(issue,range(2)))==1

def test_tools_after_terminal_rejected_by_replay():
    events=[dict(kind="submit",actor="parent",outcome="POS"),dict(kind="tool",actor="parent")]
    with pytest.raises(DataError):
        ledger.replay(events,8)

def test_duplicate_json_keys():
    raw='{"action":"submit","action":"read_note","args":{}}'
    assert adapters.parse_action(raw,"json_action",("submit","read_note"))==(None,"SCHEMA")

def test_json_must_be_object_only():
    raw='Maybe this? {"action":"read_note","args":{}}'
    assert adapters.parse_action(raw,"json_action",("read_note",))==(None,"SCHEMA")

def test_native_tool_call():
    native=dict(id="mock",type="function",function=dict(name="read_note",arguments="{}"))
    r=reply(None,choices=[dict(message=dict(content=None,tool_calls=[native]),finish_reason="tool_calls")])
    gw,sent=gateway([r],mode="native_tools")
    action,err,_=gw.send(task_key=KEY,system="test",user=RAW,allowed_actions=("read_note",),budget=budget())
    assert (action,err)==(act("read_note"),None)
    assert sent[0].get("tools")

def test_child_does_not_expand_parent_visibility():
    with Workspace(KEY[0],RAW,make_card(**CARD),budget()) as w:
        w.read_note(["L0001"])
        child=w.review("what does the next line say?")
        child.read_note(["L0002"])
        assert "L0002" not in w.spans()["included"]

def test_review_receives_data_and_can_read():
    script=[reply(act("review",question="Any prior event?",evidence_ids=[])),
            reply(act("read_note")),reply(act("return_review",finding="SUPPORT",
            evidence=POS["evidence"])),reply(act("submit",**POS))]
    _,sent,_,_=run_case(script,review_enabled=True)
    # Branch may receive the note immediately or via an S2 read.
    assert any("Review the assigned" in json.dumps(p) and "Prior DVT." in json.dumps(p)
               for p in sent)

def test_depth_zero_rejects_review():
    with Workspace(KEY[0],RAW,make_card(**CARD),budget(child_depth=0)) as w:
        with pytest.raises(DataError): w.review("prior?")

def test_prompts_cannot_override_coverage():
    try:
        value=prompts.payload(CARD,[],"PARTIAL",extra={"verified_coverage":"FULL"})
    except DataError: return
    assert json.loads(value)["verified_coverage"]=="PARTIAL"

def test_tool_definition_does_not_expose_internal_card_fields():
    _,sent,_,_=run_case([reply(act("read_definition")),reply(act("submit",**POS))])
    assert "sha256" not in json.dumps(sent[1]) and '"source"' not in sent[1]["messages"][1]["content"]

@pytest.mark.parametrize("field",["inclusion","exclusion","time_window"])
def test_blank_definition_field(field):
    with pytest.raises(DataError): make_card(**dict(CARD,**{field:"  "}))

def test_S5_blank_quote():
    with Workspace(KEY[0],"A B",make_card(**CARD),budget()) as w:
        w.read_note()
        with pytest.raises(DataError): w.record_evidence("L0001"," ","support")

def test_endpoint_cannot_change_to_unapproved_destination():
    gw,sent=gateway([reply(POS)],run="D")
    try:
        gw.endpoint.base_url="https://other.invalid"
        gw.send(task_key=KEY,system="test",user=RAW,allowed_actions=("submit",),budget=budget())
    except (AttributeError,DataError): pass
    assert not sent  # injected transport only, no network

def test_tool_count_matches_explicit_actions():
    script=[reply(act("search_note",queries=["DVT"])),
            reply(act("read_context",anchor="L0001",radius=1)),reply(act("submit",**POS))]
    row,sent,_,_=run_case(script)
    assert len(sent)==3
    assert row["budget_used"]["tool_steps"]==2

def test_review_rejects_unseen_evidence_without_mutating_history():
    with Workspace(KEY[0],RAW,make_card(**CARD),budget()) as w:
        w.read_note(["L0001"])
        previous=w.spans()
        with pytest.raises(DataError):
            w.accept_review("SUPPORT",[{"unit":"L0002","quote":"not in this line"}])
        assert w.spans()==previous

def test_budget_exhaustion_does_not_leave_running():
    s=scheduler()
    b=budget(model_requests=1)
    gw,sent=gateway([reply(act("search_note",queries=["DVT"]))])
    with s.workspace(s.claim(KEY),RAW,b) as w:
        try: run_agent(w,gw,b,s,KEY)
        except DataError: pass
    assert not s.outstanding(), (s.state,len(sent),s.audit_rows())
