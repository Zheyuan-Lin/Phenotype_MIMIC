"""S9 临床事件归属的词表与结构校验 —— 交付审查 2026-12-19。

审查给 S9 的定位是「把候选句整理为事件、主体、时间、肯否与原文位置。**无法确定
的字段留空。矛盾证据并列,不能互相覆盖。**」——所以这个模块只认五个维度的取值,
不认任何一条临床规则。既往与本次、患者与家属、疑似与否定谁该压过谁,是模型的
判断;本模块连"同一个事件"都不替它合并。

`unknown` 是**每一个**维度的合法取值,`assertion` 也不例外。审查的设计表里
肯否只列了四种确定的取值,但同一句话里写着「无法确定的属性保留 Unknown,
禁止自行补全事实」——不给"说不准"留一个格子,模型就只能在四个确定值里挑一个,
那正是自行补全。
"""

from ..contract import fail

#: 证据讲的是谁。家属史在 vte_past、dementia、depression 上是主要混淆来源。
SUBJECTS = ("patient", "family", "unknown")

#: 事件落在哪一段时间。既往/本次之分是 vte_past 与 vte_complication、
#: c_diff_past 与 c_diff_complication 这两对表型的全部差别。
TEMPORALITY = ("historical", "admission", "during_stay", "unknown")

#: 这句话是在肯定、否定、存疑还是设条件。
ASSERTIONS = ("confirmed", "negated", "suspected", "conditional", "unknown")

#: 事件此刻的状态。`resolved` 与 `active` 之分决定 c_diff_complication、
#: vte_complication 这类"本次活动性"表型能不能成立。
STATUSES = ("active", "resolved", "recurrent", "unknown")

#: 一条事件的字段。**恰好这些** —— 多余字段按 SCHEMA 拒,理由同
#: `prompts.FORBIDDEN_PAYLOAD_KEYS`:悄悄删掉只会让下次再犯。
EVENT_FIELDS = ("evidence_id", "event", "subject", "temporality",
                "assertion", "status")

_DIMENSIONS = {"subject": SUBJECTS, "temporality": TEMPORALITY,
               "assertion": ASSERTIONS, "status": STATUSES}


def check(item):
    """校验一条事件,返回规范化副本。**不裁决语义。**

    事件名原样保留(大小写、空格都不动),因为它要在报告里和原文对照;五个受控
    维度按小写比对,取值不在词表里即失败,**不静默落 unknown** —— 把一个拼错的
    `negatd` 收成"说不准"会让否定被当成未知,而这两者在评分里走的是不同格子。
    """
    if not isinstance(item, dict):
        fail(f"事件必须是对象,收到 {type(item).__name__}")
    missing = [f for f in EVENT_FIELDS if f not in item]
    if missing:
        fail(f"事件缺字段 {missing} —— 无法确定的维度填 unknown,不是省略")
    extra = sorted(set(item) - set(EVENT_FIELDS))
    if extra:
        fail(f"事件含未知字段 {extra},只允许 {list(EVENT_FIELDS)}")
    for field in ("evidence_id", "event"):
        if not isinstance(item[field], str) or not item[field].strip():
            fail(f"事件的 {field} 必须是非空字符串")
    out = {"evidence_id": item["evidence_id"].strip(),
           "event": item["event"].strip()}
    for field, allowed in _DIMENSIONS.items():
        value = item[field]
        if not isinstance(value, str) or value.strip().lower() not in allowed:
            fail(f"事件的 {field} 非法:{value!r},只允许 {list(allowed)}")
        out[field] = value.strip().lower()
    return out
