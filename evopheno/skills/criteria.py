"""S10 定义核对的冻结条件集 —— 交付审查 2026-12-19。

审查给 S10 的定位是「**只从共同冻结定义卡提取条件**,逐项列支持、反证、未确定
及对应证据 ID。由模型作最后判断。**不能补充外部标准**或用某项预测推出另一项。」

要同时满足「只从卡来」和「保留 AND、OR、数值阈值」,散文按句切分是不行的 ——
`heart failure **and** LVEF greater than 40%` 一切就把连接词切掉了。所以条件集
是一份**独立冻结的制品**,但每条条件的 `text` 必须是对应卡字段的**逐字子串**,
由 `load()` 在每次加载时核对。「不补充外部标准」因此是结构约束:想往里塞一句
卡上没有的话,加载就过不去。

**不动 `CARD_FIELDS`。** 给卡加一个结构化字段会让 16 张卡的 sha256 全变,等于
定义升版,按 definitions.py 开头那条「定义只读」要重走两位复核者签核。条件集
自带摘要,与卡的摘要分开记,两者都进 run_manifest。
"""

import hashlib
import json

from ..contract import PHENOTYPES, fail

SCHEMA = "criteria-v1"

#: 条件能引用的卡字段。`definition_text` 不在其中 —— 它是这张卡要回答的问题,
#: 不是判定条件;`no_mention` 是政策,由 validate 直接执行,不进条件矩阵。
CRITERION_FIELDS = ("inclusion", "exclusion", "time_window")

#: 纳入条件之间的关系。**只作用于 inclusion**:排除项与时间窗从不参与这个组,
#: 排除项成立是取消资格,不是"少一个纳入条件"。
GROUPS = ("ALL", "ANY")

#: 阈值比较算子。`inclusive` 不另设开关 —— `hfref` 的「Exactly 40% qualifies」
#: 就是 `<=`,`hfpef` 的「greater than 40%」就是 `>`,写在算子里一目了然,
#: 多一个布尔开关只会多一处可以写错的地方。
OPERATORS = (">", ">=", "<", "<=", "==")

#: 模型可以给每条条件挂的状态。`unresolved` 是**默认值** —— 没挂上的条件不是
#: "不满足",是"还没有证据",这两者在 S10 的输出里必须分开。
CLAIM_STATUSES = ("supported", "refuted", "unresolved")


def _text_of(card, field, criterion_id):
    if field not in CRITERION_FIELDS:
        fail(f"{criterion_id} 的 field 非法:{field!r},只允许 {list(CRITERION_FIELDS)}")
    return card[field]


def _threshold(raw, criterion_id):
    """阈值四件套。缺一不可 —— 少了单位就没法判"两个数能不能比"。"""
    if raw is None:
        return None
    if not isinstance(raw, dict):
        fail(f"{criterion_id} 的 threshold 必须是对象")
    expected = {"metric", "op", "value", "unit"}
    if set(raw) != expected:
        fail(f"{criterion_id} 的 threshold 字段应为 {sorted(expected)},"
             f"收到 {sorted(raw)}")
    if raw["op"] not in OPERATORS:
        fail(f"{criterion_id} 的算子非法:{raw['op']!r},只允许 {list(OPERATORS)}")
    if isinstance(raw["value"], bool) or not isinstance(raw["value"], (int, float)):
        fail(f"{criterion_id} 的阈值必须是数,收到 {raw['value']!r}")
    for field in ("metric", "unit"):
        if not isinstance(raw[field], str) or not raw[field].strip():
            fail(f"{criterion_id} 的 threshold.{field} 不能为空白 —— "
                 "无量纲就显式写 none,不要留空")
    return {"metric": raw["metric"].strip(), "op": raw["op"],
            "value": float(raw["value"]), "unit": raw["unit"].strip()}


def load(blob, library):
    """条件集 × 定义库 → 规范化的只读条件集,或 DataError。

    返回 `{"schema", "digest", "phenotypes"}`。**摘要随加载结果一起走** ——
    分开算会让人有机会把一份条件集的摘要记在另一份上,而 run_manifest 里那个
    摘要是日后唯一能证明"这一轮用的是哪套条件"的东西。

    Args:
        blob: `criteria.json` 读出来的对象。
        library: `definitions.Library`,条件的逐字来源。

    每条条件都要过三关:字段合法、`text` 是该卡该字段的逐字子串、阈值结构正确。
    16 个表型一个不能少 —— 缺一张卡的条件,那张卡上 S10 就只能静默跳过,
    而"技能在这个表型上没生效"会被当成"技能在这个表型上没用"。
    """
    if not isinstance(blob, dict):
        fail(f"条件集必须是对象,收到 {type(blob).__name__}")
    if blob.get("schema") != SCHEMA:
        fail(f"条件集 schema 为 {blob.get('schema')!r},当前只认 {SCHEMA!r}")
    entries = blob.get("phenotypes")
    if not isinstance(entries, dict):
        fail("条件集缺 phenotypes 映射")
    absent = sorted(set(PHENOTYPES) - set(entries))
    if absent:
        fail(f"条件集缺这些表型:{absent} —— 16 张必须齐,"
             "缺哪张那张的 S10 就静默失效")
    extra = sorted(set(entries) - set(PHENOTYPES))
    if extra:
        fail(f"条件集含 16 项之外的表型:{extra}")

    out, seen_ids = {}, set()
    for phenotype in PHENOTYPES:
        entry = entries[phenotype]
        if not isinstance(entry, dict):
            fail(f"{phenotype} 的条件项必须是对象")
        group = entry.get("group")
        if group not in GROUPS:
            fail(f"{phenotype} 的 group 非法:{group!r},只允许 {list(GROUPS)}")
        items = entry.get("criteria")
        if not isinstance(items, list) or not items:
            fail(f"{phenotype} 没有任何条件 —— 空条件集会让 S10 返回一张空表,"
                 "读起来像「全部满足」")
        card = library.read(phenotype)
        criteria = []
        for item in items:
            if not isinstance(item, dict):
                fail(f"{phenotype} 的条件必须是对象")
            unknown = sorted(set(item) - {"id", "field", "text", "threshold"})
            if unknown:
                fail(f"{phenotype} 的条件含未知字段 {unknown}")
            criterion_id = item.get("id")
            if not isinstance(criterion_id, str) or not criterion_id.strip():
                fail(f"{phenotype} 有一条条件没有 id")
            criterion_id = criterion_id.strip()
            if criterion_id in seen_ids:
                fail(f"条件 id 重复:{criterion_id}")
            seen_ids.add(criterion_id)
            text = item.get("text")
            if not isinstance(text, str) or not text.strip():
                fail(f"{criterion_id} 的 text 不能为空白")
            source = _text_of(card, item.get("field"), criterion_id)
            # **逐字子串。** 这一句就是"不补充外部标准"的全部执行力。
            if text not in source:
                fail(f"{criterion_id} 的条件不在卡的 {item['field']} 里逐字出现:"
                     f"{text!r} 不是 {source!r} 的子串 —— 条件只能从卡来")
            criteria.append({"id": criterion_id, "field": item["field"],
                             "text": text,
                             "threshold": _threshold(item.get("threshold"),
                                                     criterion_id)})
        if not any(c["field"] == "inclusion" for c in criteria):
            fail(f"{phenotype} 一条纳入条件都没有 —— 只有排除项的卡判不出 POS")
        out[phenotype] = {"group": group, "criteria": criteria,
                          "revision": card["revision"],
                          "card_sha256": card["sha256"]}
    return {"schema": SCHEMA, "digest": digest(blob), "phenotypes": out}


def digest(blob):
    """条件集的版本摘要。口径与 `definitions.card_digest` 一致。

    只摘 `schema` 与 `phenotypes` —— 来源哈希之类的出处字段另行核验,
    把它们算进来会让"同一套条件换个来源声明"变成另一个版本。
    """
    payload = json.dumps({"schema": blob.get("schema"),
                          "phenotypes": blob.get("phenotypes")},
                         sort_keys=True, separators=(",", ":"),
                         ensure_ascii=False)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


#: 无量纲的两种写法。条件集里按「无量纲就显式写 none」填 `none`,而模型从正文里
#: 读到的 `BMI 31` 后面本来就没有单位 —— 两边都当无量纲,否则 BMI 与"每周几杯"
#: 这类卡上的阈值一条都比不出来。
_DIMENSIONLESS = frozenset({"", "none"})


def _dimension(unit):
    cleaned = (unit or "").strip()
    return "" if cleaned.lower() in _DIMENSIONLESS else cleaned


def compare(threshold, value, unit):
    """按冻结阈值复算一次数值比较。

    **单位不符不比。** `LVEF 55%` 与 `BMI 31 kg/m2` 放在一起比没有意义,返回
    `None` 说明"判不了",由模型自己看;硬比会给出一个看起来确定的错答案。
    返回 `{"satisfied": True | False | None, "reason": str}`。
    """
    if threshold is None:
        return {"satisfied": None, "reason": "no_threshold"}
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return {"satisfied": None, "reason": "value_not_numeric"}
    if _dimension(unit) != _dimension(threshold["unit"]):
        return {"satisfied": None,
                "reason": f"unit_mismatch:{unit!r}≠{threshold['unit']!r}"}
    left, right, op = float(value), threshold["value"], threshold["op"]
    satisfied = {">": left > right, ">=": left >= right, "<": left < right,
                 "<=": left <= right, "==": left == right}[op]
    return {"satisfied": satisfied,
            "reason": f"{left}{op}{right}{threshold['unit']}"}
