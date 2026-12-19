"""S8 证据回查的检索逻辑 —— 交付审查 2026-12-19「基础 Agent 要给什么」。

**这里没有一个字的临床知识。** 模型交来它想找的全部表达形式(`CHF`、
`congestive heart failure`、`diastolic dysfunction`、`LVEF`),本模块只做三件
与词义无关的事:把每个词铺成正字法变体、抽出数值与单位、按出处分组。

同义词表与药物用途表**不在 v1**(2026-12-19 的方案决定)。理由不是做不出来,
是那张表会是我们按病种写的临床规则 —— 审查对 MedGemma 历史误报的约束原文是
「只用于提出核查问题,不能推断根因、筛选病例或生成按病种改判的规则」。对照组
也拿不到它,一旦加进来,A0 与 Z 的差里就混着我们的先验而不只是 Agent 的能力。
真要加,它是独立冻结的制品加一条验收项,不是这个文件里的一个常量。
"""

import re

from ..contract import fail

#: 词内分隔符。`C. difficile`、`C.difficile`、`C difficile`、`c-diff` 在真实
#: 小结里都出现,它们的差别全在这几个字符上。
_SEPARATORS = re.compile(r"[.\s\-/_]+")

#: 铺变体时用的连接符。同一个词**整体只用一种连接符**,不做笛卡尔展开 ——
#: 三段的词那样会铺出上百条查询,而搜索是逐行逐词扫的。
_JOINERS = ("", " ", "-", ".", ". ")

#: 每个概念最多铺出多少条查询。超出就按排序截断并在返回里说明 ——
#: 悄悄少搜几条会让"没搜到"这件事失去意义。
MAX_VARIANTS = 24

#: 计量单位。**这是量纲词表,不是疾病词表** —— `%` 不因为表型是 hfpef 才认识。
MEASUREMENT_UNITS = ("%", "kg/m2", "kg/m²", "mg/dL", "mEq/L", "g/dL", "mmHg",
                     "mmol/L", "mcg", "mg", "kg", "mL", "cm", "mm", "bpm",
                     "lbs", "lb", "g", "L")

_NUMBER = re.compile(r"(?<![0-9.])(\d+(?:\.\d+)?)\s*"
                     r"(%|[A-Za-z][A-Za-z/²0-9]{0,7})?")

#: 数值左边原样带回多少个字符。**不猜指标名。** 先前取"最近的那个字母块",
#: 于是 `Last LVEF was 55%` 的指标被标成 `was` —— 哪个词是指标是语义,
#: 按分工该由模型判,Python 只负责把左邻原文交出去。
_LOOKBEHIND = 32


def _plurals(token):
    """最后一个词的单复数互换。纯形态,不查词典。

    **缩写不变复数。** 全大写或带数字的词当缩写处理 —— 否则 `LVEF` 会铺出
    `LVEFs` 和 `LVEFes`,搜索白跑两趟,返回里还多两条没人看得懂的查询。
    `es` 只加在真会那样变的词尾上(s、x、z、ch、sh)。
    """
    out = {token}
    if token.upper() == token or any(c.isdigit() for c in token):
        return out
    lowered = token.lower()
    if lowered.endswith("ies") and len(token) > 3:
        out.add(token[:-3] + "y")
    elif lowered.endswith("is") and len(token) > 2:
        out.add(token[:-2] + "es")      # metastasis → metastases
    elif lowered.endswith(("ses", "xes", "zes", "ches", "shes")):
        out.add(token[:-2])
    elif lowered.endswith("s") and len(token) > 1:
        out.add(token[:-1])
    else:
        out.add(token + "s")
        if lowered.endswith(("s", "x", "z", "ch", "sh")):
            out.add(token + "es")
    return out


def variants(term):
    """一个概念 → 它的正字法变体,去重后排序。

    大小写**不在这里处理** —— `text.search` 已经按 ASCII 折叠大小写了,在这里
    再铺一遍只会让查询数翻倍而命中集合一个不变。
    """
    if not isinstance(term, str) or not term.strip():
        fail("检索概念不能为空白 —— 空词会匹配任意位置,那不叫命中")
    tokens = [t for t in _SEPARATORS.split(term.strip()) if t]
    if not tokens:
        fail(f"检索概念 {term!r} 里没有可搜的字符")
    out = {term.strip()}
    for joiner in _JOINERS:
        out.add(joiner.join(tokens))
        for last in _plurals(tokens[-1]):
            out.add(joiner.join(tokens[:-1] + [last]))
    ordered = sorted(v for v in out if v.strip())
    return ordered[:MAX_VARIANTS], len(ordered) > MAX_VARIANTS


def numbers(unit_text):
    """一行里的数值与单位 → `[{metric, value, unit, span}]`。

    `span` 是**该行内的字节偏移**,与 `text.units()` 的区间同一把尺子,所以调用
    方加上行首偏移就是全局坐标。`before` 是数值左邻的原文,原样给出,**不标注
    哪个词是指标** —— 那是语义。不作任何比较:比较是 S10 按冻结阈值做的事。
    """
    if not isinstance(unit_text, str):
        fail(f"抽取数值要字符串,收到 {type(unit_text).__name__}")
    found = []
    for match in _NUMBER.finditer(unit_text):
        unit = (match.group(2) or "").strip()
        if unit and unit not in MEASUREMENT_UNITS:
            # 不认识的后缀不当单位 —— `55 year` 里的 `year` 不是量纲,
            # 但数值本身仍然留着,由模型自己看上下文。
            unit = ""
        before = unit_text[max(0, match.start() - _LOOKBEHIND):match.start()]
        start = len(unit_text[:match.start()].encode("utf-8"))
        end = start + len(match.group(0).rstrip().encode("utf-8"))
        found.append({"value": float(match.group(1)), "unit": unit,
                      "before": before.strip(), "span": [start, end]})
    return found
