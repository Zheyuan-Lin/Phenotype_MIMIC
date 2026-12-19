"""A01 验收 —— 12 个技能样例一路走到提交与导出,取自 2026-12-18 的离线复跑审查。

6 个合法终态落 POS/NEG/UNKNOWN,6 个无剩余机会的错误提案落 FAIL **并保留拒绝原因**。
只改了夹具路径解析(审查包把夹具放在自己的 docs/ 下),断言一字未动。
"""

import json
import pytest
import fixture_path
from test_boundaries import KEY, budget, scheduler

FIXTURE = fixture_path.find("EvoPheno_Skill_Fixtures_v1.json")
if FIXTURE is None:
    pytest.skip("找不到技能夹具(docs/ 已被 gitignore)", allow_module_level=True)
cases = json.loads(FIXTURE.read_text())["cases"]
@pytest.mark.parametrize("c",cases,ids=lambda c:c["case"])
def test_commit_and_export(c):
    raw=c["raw_note"]
    sched=scheduler(raw)
    lease=sched.claim(KEY)
    with sched.workspace(lease,raw,budget()) as ws:
        ws.read_note(c["visible_ids"])
        # Fixture-only receipt. This checks S7 -> scheduler -> projection, not transport.
        ws.confirm_sent(c["visible_ids"],truncated=False)
        result=ws.submit(c["mock_output"],repairable=False)
        assert result["terminal"]
        sched.commit(lease,result["final_state"],reason=result["error_code"])
    assert sched.outstanding()==[]
    # 清单声明了原文哈希,所以预测多带第六列 —— 没有它,启用哈希核验的受控运行
    # 跑得完却评不了分(审查 2026-12-19)。
    assert sched.predictions()==[dict(run_id="V0",split="synthetic",doc_key=KEY[0],
                                    phenotype=KEY[1],final_state=c["expected_final"],
                                    note_sha256=c["sha256"])]
    audit=sched.audit_rows()
    assert len(audit)==1 and (audit[0]["stop_reason"] or "OK")==c["reason"]
