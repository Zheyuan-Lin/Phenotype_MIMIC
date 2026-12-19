"""检查与写入的原子性 —— 审查 2026-12-18 的线程交错构造。

审查用行跟踪让两个线程在**检查之后、写入之前**同步等待,于是:预算上限 1 却被
用掉 2 次;两个相反的提交都向调用者返回成功,最终表只剩一行。两处都是
check-then-act。

这里不复制那套行跟踪(它绑死在当时的行号上),改为直接并发调用:竞态若还在,
多跑几轮总会撞上;竞态若已关闭,结果必然是"恰好一个成功"。
"""

import threading
from concurrent.futures import ThreadPoolExecutor

import pytest

from evopheno.scoring.manifest import projection
from evopheno import Budget, DataError, Library, Scheduler, build, make_card

CARD = dict(phenotype="vte_past", definition_text="既往 DVT/PE",
            inclusion="原文记载既往事件", exclusion="仅本次住院的活动事件",
            time_window="本次住院之前", no_mention="NEG",
            source="MIPA 补充表 S1", revision="2026-12-17")
RAW = "Prior DVT.\nStable."
KEY = ("d1", "vte_past")


def scheduler():
    manifest = build(
        scope=("vte_past",), tasks=[(*KEY, "ENABLED")],
        patient_of={"d1": "pat-1"}, reference={KEY: 1},
        meta=dict(dataset_version="v1", split="build", reference_sha256="ref",
                  baseline_run_id="r-base", candidate_run_id="r-cand",
                  scoring_version="test"))
    return Scheduler(projection(manifest), Library([make_card(**CARD)]), "r-base")


def _race(calls, rounds=200):
    """并发跑同一组调用若干轮,回收成功与异常。"""
    outcomes = []
    for _ in range(rounds):
        gate = threading.Barrier(len(calls))

        def run(call):
            gate.wait()
            try:
                return ("ok", call())
            except DataError as err:
                return ("rejected", str(err)[:40])

        with ThreadPoolExecutor(len(calls)) as pool:
            outcomes.append(list(pool.map(run, calls)))
    return outcomes


def test_budget_cannot_be_overspent_by_interleaving():
    """上限 1,两个线程同时花 —— 必须恰好一个成功,`used` 不得超过上限。"""
    for _ in range(50):
        budget = Budget(model_requests=1)
        spend = lambda: budget.spend("model_requests")        # noqa: E731
        results = _race([spend, spend], rounds=1)[0]
        assert sum(kind == "ok" for kind, _ in results) == 1
        assert budget.used["model_requests"] == 1


def test_opposite_commits_cannot_both_report_success():
    """两个相反的终态同时提交 —— 一个成功,另一个必须明确冲突。"""
    for _ in range(50):
        sched = scheduler()
        lease = sched.claim(KEY)
        with sched.workspace(lease, RAW, Budget(tool_steps=4)) as ws:
            ws.read_note()
            ws.confirm_sent(["L0001", "L0002"], truncated=False)
            ws.submit({"label": "POS", "basis": "SUPPORT",
                       "evidence": [{"unit": "L0001", "quote": "Prior DVT."}]})
        results = _race([lambda: sched.commit(KEY, "POS"),
                         lambda: sched.commit(KEY, "NEG")], rounds=1)[0]
        kinds = [kind for kind, _ in results]
        assert kinds.count("ok") == 1, results
        assert len(sched.predictions()) == 1
        assert sched.predictions()[0]["final_state"] == "POS"


def test_two_identical_commits_are_both_accepted_as_one_row():
    """同一终态并发重放是幂等的,不是冲突 —— 但仍然只有一行。"""
    sched = scheduler()
    lease = sched.claim(KEY)
    with sched.workspace(lease, RAW, Budget(tool_steps=4)) as ws:
        ws.read_note()
        ws.confirm_sent(["L0001", "L0002"], truncated=False)
        ws.submit({"label": "POS", "basis": "SUPPORT",
                   "evidence": [{"unit": "L0001", "quote": "Prior DVT."}]})
    commit = lambda: sched.commit(KEY, "POS")                 # noqa: E731
    results = _race([commit, commit], rounds=1)[0]
    assert all(kind == "ok" for kind, _ in results)
    assert len(sched.predictions()) == 1


def test_only_one_workspace_per_task():
    """第二个工作区会把耗尽的额度清零,所以同一任务只发一次。"""
    sched = scheduler()
    lease = sched.claim(KEY)
    sched.workspace(lease, RAW, Budget(tool_steps=4))
    with pytest.raises(DataError, match="已发过工作区"):
        sched.workspace(lease, RAW, Budget(tool_steps=4))


def test_expired_lease_cannot_write():
    """终态写下后凭证失效 —— 过期持有者禁止写入。"""
    sched = scheduler()
    lease = sched.claim(KEY)
    sched.commit(lease, "FAIL", reason="TIMEOUT")
    with pytest.raises(DataError, match="凭证已过期"):
        sched.workspace(lease, RAW, Budget(tool_steps=4))
