"""Offline ensembles and complementarity: combine finished predictions, no model requests.

Predictions are "0" / "1" / "FAIL". FAIL abstains in a vote and counts as wrong elsewhere,
as in `score()`. `oracle()` uses the reference and is an analysis upper bound only.
"""

from ..core import fail

# Pre-registered: FAIL abstains; a label needs a strict majority of all voters,
# otherwise (tie, too many abstentions) the result is FAIL.
VOTE_RULE = "strict majority of all voters; FAIL abstains; otherwise FAIL"


def _same_keys(named):
    keysets = {name: set(p) for name, p in named.items()}
    first = next(iter(keysets.values()))
    for name, keys in keysets.items():
        if keys != first:
            fail(f"{name}: task keys differ from the other runs")
    return sorted(first)


def majority(named):
    """{name: {key: prediction}} -> {key: majority prediction}."""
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
    """How many of A's errors B fixes, and how often B is wrong when A is right."""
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
    """A task counts as recoverable if any run got it right; analysis only."""
    keys = [k for k in _same_keys(named) if gold[k] is not None]
    hit = sum(any(_right(p[k], gold[k]) for p in named.values()) for k in keys)
    return {"tasks": len(keys), "any_right": hit,
            "any_right_rate": hit / len(keys) if keys else None,
            "all_wrong": len(keys) - hit, "analysis_only": True}
