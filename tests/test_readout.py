"""端点读出与判定策略 —— 方案 CV2 §11。

两条底线各有一组测试:缺失候选绝不作零概率处理;超限不静默截断。
"""

from __future__ import annotations

import math

import pytest

from cohort_validity.infer.readout import (
    CandidateLogprobs,
    EndpointChanged,
    EndpointFingerprint,
    assert_same_endpoint,
    hard_label_from,
    read,
    score_from,
)
from cohort_validity.thresholds.fit import (
    SCORE_STRATEGIES,
    STRATEGY_ORDER,
    Observation,
    available_strategies,
    resolve,
)

# ------------------------------------------------- 分数读出

def test_score_is_the_logprob_difference():
    score, status = score_from(CandidateLogprobs(logprob_0=-2.0, logprob_1=-0.5))
    assert status == "ok"
    assert score == pytest.approx(1.5)


def test_equal_logprobs_give_exactly_zero_and_count_as_positive():
    score, _ = score_from(CandidateLogprobs(-1.0, -1.0))
    assert score == 0.0
    # s >= threshold,边界归阳
    obs = Observation("A", score=0.0, reference=1)
    assert resolve(obs, strategy="T0", threshold=0.0).label == 1


@pytest.mark.parametrize("c", [
    CandidateLogprobs(logprob_0=None, logprob_1=-0.5),
    CandidateLogprobs(logprob_0=-2.0, logprob_1=None),
    CandidateLogprobs(logprob_0=None, logprob_1=None),
])
def test_missing_candidate_is_never_treated_as_zero_probability(c):
    """补 0 会变成概率 1,补 -inf 会变成概率 0 —— 两种都在凭空造判断。"""
    score, status = score_from(c)
    assert score is None
    assert status == "missing_candidate"


def test_infinite_logprob_is_also_rejected():
    score, status = score_from(CandidateLogprobs(-math.inf, -0.5))
    assert score is None
    assert status == "missing_candidate"


def test_identical_candidate_tokens_invalidate_the_score_mode():
    """若 tokenizer 把 0 和 1 映射到同一个 token,分数之差恒为 0。"""
    score, status = score_from(
        CandidateLogprobs(-1.0, -0.5, token_0="▁", token_1="▁")
    )
    assert score is None
    assert status == "identical_candidate_tokens"


def test_distinct_tokens_pass():
    score, status = score_from(
        CandidateLogprobs(-1.0, -0.5, token_0="0", token_1="1")
    )
    assert status == "ok" and score == pytest.approx(0.5)


# ------------------------------------------------- 硬标签解析

@pytest.mark.parametrize("raw,expected", [("1", 1), ("0", 0), (" 1 ", 1), ("0\n", 0)])
def test_well_formed_hard_labels_parse(raw, expected):
    label, status = hard_label_from(raw)
    assert (label, status) == (expected, "ok")


@pytest.mark.parametrize("raw", [
    "Yes", "1.", "The answer is 1", "01", "2", "true", "1 (hypertension present)",
])
def test_illegal_output_is_logged_not_leniently_parsed(raw):
    """提示词要求只回一个 ASCII 数字。放宽解析等于偷偷改了任务。"""
    label, status = hard_label_from(raw)
    assert label is None
    assert status == "illegal_output"


def test_empty_and_absent_outputs_are_distinguished():
    assert hard_label_from("")[1] == "empty_output"
    assert hard_label_from("   ")[1] == "empty_output"
    assert hard_label_from(None)[1] == "transport_failure"


# ------------------------------------------------- 超限

def test_context_limit_overrides_everything():
    """被截断的输入上得出的答案不是对完整小结的判定。"""
    out = read(
        candidates=CandidateLogprobs(-2.0, -0.5),
        raw_output="1",
        context_limit_exceeded=True,
    )
    assert out.score is None and out.hard_label is None
    assert out.status == "context_limit_exceeded"
    assert not out.usable


# ------------------------------------------------- 回退阶梯

def test_score_mode_uses_the_score():
    out = read(candidates=CandidateLogprobs(-2.0, -0.5), raw_output="1")
    assert out.score == pytest.approx(1.5)
    r = resolve(Observation("A", out.score, 1, out.hard_label), strategy="T2")
    assert (r.label, r.source) == (1, "score")


def test_missing_score_falls_back_to_the_hard_label_and_says_so():
    out = read(candidates=CandidateLogprobs(None, None), raw_output="0")
    assert out.score is None and out.hard_label == 0
    r = resolve(Observation("A", out.score, 1, out.hard_label), strategy="T2")
    assert (r.label, r.source) == (0, "hard_fallback"), "回退必须可报告数量"


def test_both_missing_is_invalid_not_negative():
    out = read(candidates=CandidateLogprobs(None, None), raw_output="maybe")
    r = resolve(Observation("A", out.score, 1, out.hard_label), strategy="T2")
    assert r.label is None and r.source == "invalid"
    assert r.is_invalid


def test_h_strategy_ignores_the_score_entirely():
    r = resolve(Observation("A", score=9.9, reference=0, hard_label=0), strategy="H")
    assert (r.label, r.source) == (0, "hard")


def test_h_strategy_without_a_hard_label_is_invalid():
    r = resolve(Observation("A", score=9.9, reference=0, hard_label=None), strategy="H")
    assert r.is_invalid


# ------------------------------------------------- 策略可用性

def test_binary_only_endpoint_disables_score_strategies():
    """方案 §11:只有二值时停用需要连续分数的主对照,其余队列分析继续。"""
    assert available_strategies(has_scores=False) == ("H",)
    assert set(available_strategies(has_scores=True)) == set(STRATEGY_ORDER)
    assert SCORE_STRATEGIES == {"T0", "T1", "T2"}


def test_h_is_first_in_the_registered_order():
    """并列时按登记顺序,且分支只依据可用字段,不依据哪套结果更好。"""
    assert STRATEGY_ORDER[0] == "H"


# ------------------------------------------------- 端点指纹

def test_fingerprint_is_stable_and_covers_visible_parameters():
    fp = EndpointFingerprint("ep1", "m", "r1", "tpl", 8192, (("temperature", "0"),))
    assert fp.digest() == fp.digest()
    other = EndpointFingerprint("ep1", "m", "r1", "tpl", 8192, (("temperature", "1"),))
    assert fp.digest() != other.digest()


def test_unknown_settings_are_recorded_as_unknown_not_guessed():
    fp = EndpointFingerprint("ep1", None, None, None, None)
    assert fp.digest()  # 不抛异常,"未知"本身是可报告的信息


def test_changed_endpoint_blocks_mixing_batches():
    registered = EndpointFingerprint("ep1", "m", "r1", "tpl", 8192).digest()
    assert_same_endpoint(EndpointFingerprint("ep1", "m", "r1", "tpl", 8192), registered)
    with pytest.raises(EndpointChanged, match="隔离该批次"):
        assert_same_endpoint(
            EndpointFingerprint("ep1", "m", "r2", "tpl", 8192), registered
        )
