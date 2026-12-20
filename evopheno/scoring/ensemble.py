"""离线集成与互补分析 —— 只组合已有预测,不发任何模型请求。

预测取值 "0" / "1" / "FAIL"。FAIL 在投票里是弃权,在对错统计里算错(与 `score()` 一致)。
`oracle()` 用到参考,只能用于分析上限,不是可部署方案。
"""

from ..core import fail

#: 预先登记的投票规则:FAIL 不投票;某一标签必须拿到**全部投票者**的严格多数,
#: 否则(平票、弃权太多)记 FAIL。
VOTE_RULE = "strict majority of all voters; FAIL abstains; otherwise FAIL"


def _same_keys(named):
    keysets = {name: set(p) for name, p in named.items()}
    first = next(iter(keysets.values()))
    for name, keys in keysets.items():
        if keys != first:
            fail(f"{name} 的任务键与其他组不同,不能组合")
    return sorted(first)


def majority(named):
    """{名: {键: 预测}} → {键: 多数票预测}。"""
    keys = _same_keys(named)
    voters = len(named)
    out = {}
    for key in keys:
        votes = [p[key] for p in named.values()]
        ones, zeros = votes.count("1"), votes.count("0")
        out[key] = "1" if 2 * ones > voters else "0" if 2 * zeros > voters else "FAIL"
    return out


def _right(pred, gold):
    return pred != "FAIL" and int(pred) == gold


def complementarity(a, b, gold):
    """B 能补 A 多少错、又会在 A 对时唱反调多少。只计参考有效的键。"""
    keys = [k for k in _same_keys({"a": a, "b": b}) if gold[k] is not None]
    a_wrong = [k for k in keys if not _right(a[k], gold[k])]
    a_right = [k for k in keys if _right(a[k], gold[k])]
    rescue = sum(_right(b[k], gold[k]) for k in a_wrong)
    harm = sum(not _right(b[k], gold[k]) for k in a_right)

    def ratio(x, n):
        return x / n if n else None

    p_rescue, p_harm = ratio(rescue, len(a_wrong)), ratio(harm, len(a_right))
    return {"tasks": len(keys),
            "a_wrong": len(a_wrong), "b_right_when_a_wrong": rescue,
            "p_b_right_given_a_wrong": p_rescue,
            "a_right": len(a_right), "b_wrong_when_a_right": harm,
            "p_b_wrong_given_a_right": p_harm,
            "both_wrong": len(a_wrong) - rescue,
            "disagreement_rate": ratio(sum(a[k] != b[k] for k in keys), len(keys)),
            "selection_score": None if p_rescue is None or p_harm is None
            else p_rescue - p_harm}


def oracle(named, gold):
    """任一组答对即算可恢复 —— 理论纠错上限,仅供分析。"""
    keys = [k for k in _same_keys(named) if gold[k] is not None]
    hit = sum(any(_right(p[k], gold[k]) for p in named.values()) for k in keys)
    return {"tasks": len(keys), "any_right": hit,
            "any_right_rate": hit / len(keys) if keys else None,
            "all_wrong": len(keys) - hit, "analysis_only": True}
