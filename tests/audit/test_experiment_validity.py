"""让实验**不正确**的六个口子,每个一条回归测试。

来自 2026-12-19 的扫描。这些不是崩溃,是会让结果看起来正常而结论错误的东西 ——
所以每条都断言"被拒绝"或"被分开记",而不是断言某个返回值。
"""

import pytest

from evopheno import DataError, Library, Scheduler, build, make_card
from evopheno.contract import ALLOWED_SPLITS, check_split
from evopheno.scoring import structural_summary, unify
from evopheno.scoring.manifest import PAIRED_FINGERPRINT, projection
from evopheno.skills import prompts

CARD = dict(phenotype="vte_past", definition_text="x", inclusion="x",
            exclusion="x", time_window="x", no_mention="NEG",
            source="s", revision="1")
KEY = ("d1", "vte_past")
META = dict(dataset_version="v", split="build", reference_sha256="r",
            baseline_run_id="D", candidate_run_id="V0", scoring_version="s")


def manifest(**over):
    meta = {**META, **over.pop("meta", {})}
    return build(scope=("vte_past",), tasks=[(*KEY, "ENABLED")],
                 patient_of={KEY[0]: "p1"}, reference={KEY: 1}, meta=meta, **over)


# ------------------------------------------------ 1 分区闸

def test_val_and_test_are_closed_this_round():
    """§01.1、§09:首轮关闭 Val 与 Test。原先代码一个闸都没有。"""
    assert ALLOWED_SPLITS == ("synthetic", "build")
    for split in ("val", "test", "Build", "BUILD", ""):
        with pytest.raises(DataError, match="本轮不允许运行"):
            check_split(split)
    for split in ALLOWED_SPLITS:
        assert check_split(split) == split


@pytest.mark.parametrize("split", ["val", "test"])
def test_the_gate_is_enforced_at_both_entry_points(split):
    """清单构造与调度器两处都要拦 —— 只拦一处等于没拦。"""
    with pytest.raises(DataError, match="本轮不允许运行"):
        manifest(meta={"split": split})
    bad = projection(manifest())
    bad["meta"] = {**bad["meta"], "split": split}
    with pytest.raises(DataError, match="本轮不允许运行"):
        Scheduler(bad, Library([make_card(**CARD)]), "D")


# ------------------------------------------------ 2 整行逐字

def test_prompt_tells_the_model_to_copy_the_whole_line():
    assert "Copy the whole line byte for byte" in prompts.SHARED_V1
    assert "change nothing" in prompts.SHARED_V1


# ------------------------------------------------ 3 结构失败与临床结果分列

def test_audit_rows_separate_repair_from_reasoning():
    """§05.2 的三项。D 不能修复,所以两臂的 structural_rejections 才可比。"""
    s = Scheduler(projection(manifest()), Library([make_card(**CARD)]), "D")
    lease = s.claim(KEY)
    raw = "Prior DVT.\nStable."
    from evopheno.runtime.budget import Budget
    with s.workspace(lease, raw, Budget(tool_steps=4, model_requests=4)) as ws:
        ws.read_note()
        ws.confirm_sent(["L0001", "L0002"], truncated=False)
        ws.submit({"label": "POS", "basis": "SUPPORT",
                   "evidence": [{"unit": "L0001", "quote": "not there"}]})
        ws.submit({"label": "POS", "basis": "SUPPORT",
                   "evidence": [{"unit": "L0001", "quote": "Prior DVT."}]})
    s.commit(lease, "POS")
    row = s.audit_rows()[0]
    assert row["submission_attempts"] == 2
    assert row["first_proposal_valid"] is False
    assert row["structural_rejections"] == 1
    assert row["rejection_codes"] == ["BAD_QUOTE"]
    assert row["repaired_after_rejection"] is True

    summary = structural_summary(s.audit_rows())
    assert summary["tasks"] == 1
    assert summary["first_proposal_valid"] == 0
    assert summary["tasks_with_structural_rejection"] == 1
    assert summary["repaired_after_rejection"] == 1
    assert summary["repair_rate"] == 1.0
    assert summary["rejection_codes"] == {"BAD_QUOTE": 1}


def test_structural_summary_separates_contract_from_technical_failures():
    rows = [{"final_state": "FAIL", "stop_reason": "BAD_QUOTE",
             "first_proposal_valid": False, "structural_rejections": 1,
             "rejection_codes": ["BAD_QUOTE"], "repaired_after_rejection": False},
            {"final_state": "FAIL", "stop_reason": "TIMEOUT",
             "first_proposal_valid": None, "structural_rejections": 0,
             "rejection_codes": [], "repaired_after_rejection": False},
            {"final_state": "POS", "stop_reason": None,
             "first_proposal_valid": True, "structural_rejections": 0,
             "rejection_codes": [], "repaired_after_rejection": False}]
    s = structural_summary(rows)
    assert s["terminal_contract_failures"] == 1
    assert s["terminal_technical_failures"] == 1
    assert s["first_proposal_valid_rate"] == 1 / 3


# ------------------------------------------------ 4 跨运行一致性

def _preds(run_id, split="build"):
    return [{"run_id": run_id, "split": split, "doc_key": KEY[0],
             "phenotype": KEY[1], "final_state": "POS"}]


def _prints(**over):
    base = {f: "same" for f in PAIRED_FINGERPRINT}
    return {"D": dict(base), "V0": {**base, **over}}


def test_two_arms_must_share_definitions_prompts_and_model():
    """原先这三项一个都不核 —— 定义 v1 的 D 对定义 v2 的 V0 能顺利出分。"""
    m = manifest()
    ok = unify(_preds("D"), _preds("V0"), m, fingerprints=_prints())
    assert len(ok) == 1
    for field in PAIRED_FINGERPRINT:
        with pytest.raises(DataError, match=f"两臂的 {field} 不同"):
            unify(_preds("D"), _preds("V0"), m,
                  fingerprints=_prints(**{field: "drifted"}))


def test_an_unfilled_fingerprint_is_refused():
    """两臂都没填时才轮到「未填」—— 只有一臂没填会先撞上「两臂不同」。"""
    blank = {run: {f: None for f in PAIRED_FINGERPRINT} for run in ("D", "V0")}
    with pytest.raises(DataError, match="未填"):
        unify(_preds("D"), _preds("V0"), manifest(), fingerprints=blank)


def test_a_missing_arm_fingerprint_is_refused():
    with pytest.raises(DataError, match="缺这些运行的执行指纹"):
        unify(_preds("D"), _preds("V0"), manifest(), fingerprints={"D": {}})


def test_fingerprint_must_agree_with_the_frozen_manifest():
    m = manifest(meta={"definitions_sha256": "frozen-value"})
    with pytest.raises(DataError, match="与清单声明不符"):
        unify(_preds("D"), _preds("V0"), m, fingerprints=_prints())


# ------------------------------------------------ 5 摘要钉死

def test_prompt_digest_is_pinned_not_self_compared():
    assert prompts.registry_digest() == prompts.APPROVED_DIGEST
    assert prompts.check_registry() == prompts.APPROVED_DIGEST


# ------------------------------------------------ 6 预测侧收不到金标

def test_scheduler_refuses_a_manifest_carrying_gold():
    """§01.2:传给 Scheduler 的必须是裁剪后的投影,不是「我不访问那个键」。"""
    full = manifest()
    assert "gold" in full
    with pytest.raises(DataError, match="清单含 gold"):
        Scheduler(full, Library([make_card(**CARD)]), "D")
    trimmed = projection(full)
    assert "gold" not in trimmed
    assert Scheduler(trimmed, Library([make_card(**CARD)]), "D").manifest["k"] == 1


def test_projection_keeps_everything_the_predictor_needs():
    full = manifest()
    trimmed = projection(full)
    assert set(full) - set(trimmed) == {"gold"}
    for needed in ("scope", "keys", "k", "patient_of", "note_sha256", "meta",
                   "enabled_per_doc", "disabled", "fingerprint"):
        assert needed in trimmed


def test_run_manifest_carries_the_fingerprint_for_reconcile():
    s = Scheduler(projection(manifest(meta={"definitions_sha256": "abc"})),
                  Library([make_card(**CARD)]), "D")
    from evopheno.runtime.budget import Budget
    doc = s.run_manifest(model={"served_model_id": "m"}, budget=Budget(),
                         roles=["predictor"], feedback={})
    assert doc["fingerprint"]["definitions_sha256"] == "abc"
    assert doc["fingerprint"]["prompts_digest"] == prompts.APPROVED_DIGEST
    assert doc["fingerprint"]["model_fingerprint"] == "m"


# ============================================================ Z 是独立基线

def test_zeroshot_cannot_fail_on_citation_format():
    """Z 的失败只可能是解析失败,**不可能是引文格式失败**。

    这是 Z 与 D 的分界,也是 Z 必须有独立执行路径的理由:D 要求逐字引文,
    "抄错一个空格"就记一次任务失败,于是 Z 作为基线时,它与 A0 的差里混着
    格式失败而不只是临床判断(实验设计 2026-12-19)。
    """
    from evopheno.skills.validate import submit as submit_d
    from evopheno.skills.validate import submit_label

    # 真实小结里 8.6% 的行带有行内连续空格(2026-12-19 实测)。模型把它们收成
    # 一个空格,临床判断完全正确,D 上却是一次 BAD_QUOTE。
    raw = "Past medical  history: DVT."
    quoted = {"label": "POS", "basis": "SUPPORT",
              "evidence": [{"unit": "L0001",
                            "quote": "Past medical history: DVT."}]}
    assert submit_d(quoted, raw, ["L0001"], "NEG", repairable=False,
                    verified_ids=["L0001"])["error_code"] == "BAD_QUOTE"
    # Z 上同一个判断只报标签,没有可抄错的东西
    assert submit_label({"label": "POS"},
                        request_coverage="FULL")["final_state"] == "POS"


def test_zeroshot_refuses_a_clinical_label_on_a_truncated_request():
    """Z 没有引文可查,所以"看过全文"只能靠本次请求确实带了全文(验收项 T04)。"""
    from evopheno.skills.validate import submit_label

    out = submit_label({"label": "NEG"}, request_coverage="PARTIAL")
    assert (out["final_state"], out["error_code"]) == ("FAIL", "CONTEXT_LOSS")


def test_zeroshot_does_not_guess_a_label_out_of_an_explanation():
    """T03:只接受**恰有** label 的对象。多一个字段就是多一个字段。"""
    from evopheno.skills.validate import submit_label

    for proposal in ({"label": "POS", "reason": "mentions DVT"},
                     {"label": "POS", "basis": "SUPPORT", "evidence": []},
                     {"label": "FAIL"}, {"label": "pos"}, "POS"):
        out = submit_label(proposal, request_coverage="FULL")
        assert out["error_code"] == "SCHEMA", proposal


def test_the_two_arms_share_everything_but_the_output_contract():
    """同一份正文、同一张卡、同一个首屏 —— 差别只在输出合同上。"""
    from evopheno.runtime.loop import run_direct, run_zeroshot
    import inspect

    for fn in (run_zeroshot, run_direct):
        names = list(inspect.signature(fn).parameters)
        assert names[:5] == ["ws", "gateway", "budget", "scheduler", "task_key"]
        assert "context_tokens" in names


# ================================================ BMI 端点文档对照(2026-12-19)

def test_a_fenced_json_object_is_unwrapped_but_prose_is_not():
    """整段代码围栏是传输外壳,剥掉它不是"从散文里猜标签"(验收项 T03)。

    不剥的后果是实打实的:gemma、llama 这类即便被要求不要 markdown 也惯于把
    JSON 包进 ```json,于是整轮 8,256 个任务**全部**记成 FAIL,而那是外壳问题。
    """
    import json as _json
    from evopheno.runtime.adapters import parse_action
    from evopheno.skills import prompts

    allowed = prompts.ALLOWED_ACTIONS["zeroshot"]
    body = _json.dumps({"label": "NEG"})
    for wrapped in (body, f"```json\n{body}\n```", f"```\n{body}\n```"):
        action, _ = parse_action(wrapped, "json_action", allowed)
        assert action is not None and action["args"] == {"label": "NEG"}, wrapped
    # 围栏外面有任何非空白内容就不剥 —— 那才是"猜"
    for guessy in (f"Answer:\n```json\n{body}\n```", f"Here it is: {body}",
                   f"```\n{body}\n```\n```\n{body}\n```"):
        assert parse_action(guessy, "json_action", allowed) == (None, "SCHEMA")


def test_base_url_may_not_already_carry_the_api_path():
    """服务文档给 medgemma 的是带 `/v1/completions` 的完整地址。

    整条粘进来会拼成 `/v1/completions/v1/completions`,服务回 404,而 404 被
    当成配置阻断 —— 排查时看到的却是"路径或服务名不符"。
    """
    from evopheno.runtime.gateway import Endpoint

    hosts = ("llm1.example",)

    def make(url, api):
        return Endpoint(alias="med27", served_model_id="m", base_url=url,
                        api=api, adapter_mode="json_action",
                        service_revision="r", allowed_hosts=hosts)

    # 尾斜杠照样吃掉(文档里 gpt-oss 那一行就带尾斜杠)
    assert make("http://llm1.example:8000/gpt-oss-120b/", "chat").url == \
        "http://llm1.example:8000/gpt-oss-120b/v1/chat/completions"
    assert make("http://llm1.example:8000/medgemma-27b", "completions").url == \
        "http://llm1.example:8000/medgemma-27b/v1/completions"
    with pytest.raises(DataError, match="已经带了接口路径"):
        make("http://llm1.example:8000/medgemma-27b/v1/completions", "completions")
