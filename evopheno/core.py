"""共用词汇:16 个表型、错误类型、标签解析 —— docs 06「首先确定谁进入分母」。

最终状态只有三种:字符串 "0"、"1" 和 "FAIL"。FAIL 是**运行状态**,不是临床判断;
UNKNOWN 在 v3 中不存在。模型回复只接受一个单字段 JSON 对象 `{"label": 0|1}`。
"""

import json
import re

#: 16 个临床表型。`none` 是派生标志,不是第 17 项。
PHENOTYPES = (
    "alcohol_abuse", "c_diff_complication", "c_diff_past", "dementia",
    "depression", "diabetes_type_1", "diabetes_type_2", "hfpef", "hfref",
    "hypertension", "metastatic_cancer", "obesity", "rheumatoid_arthritis",
    "sle", "vte_complication", "vte_past",
)

FINAL_STATES = ("0", "1", "FAIL")

SPLITS = ("build", "val", "test")


class DataError(RuntimeError):
    """输入、配置或产物不满足协议。一律中止,不降级为警告。"""


class ConfigBlocked(DataError):
    """配置层面的阻断(路由、模型身份、上下文、未批准地址)。停止整个配置,
    不是一次任务失败。"""


def fail(msg):
    raise DataError(msg)


def _unique_keys(pairs):
    keys = [k for k, _ in pairs]
    if len(keys) != len(set(keys)):
        raise ValueError("duplicate key")
    return dict(pairs)


#: 整段被一个代码围栏包住。围栏是传输外壳,剥掉是无歧义还原;围栏外有任何内容就不剥。
_FENCE = re.compile(r"\A```[A-Za-z0-9_+-]*[ \t]*\r?\n(.*?)\r?\n?```\Z", re.DOTALL)


def unfence(text):
    stripped = (text or "").strip()
    found = _FENCE.match(stripped)
    return found.group(1).strip() if found else stripped


def parse_object(text):
    """整段回复必须恰好是一个 JSON 对象,前后无散文、无重复键。否则返回 None。"""
    body = unfence(text)
    if not (body.startswith("{") and body.endswith("}")):
        return None
    try:
        parsed = json.loads(body, object_pairs_hook=_unique_keys)
    except ValueError:
        return None
    return parsed if isinstance(parsed, dict) else None


def label_of(obj):
    """`{"label": 0|1}` → 0 或 1;其他任何形状返回 None(验收 I2)。

    值必须是整数:布尔值、1.0、字符串 "1"、额外键、空值一律不接受。
    """
    if not isinstance(obj, dict) or set(obj) != {"label"}:
        return None
    value = obj["label"]
    if type(value) is not int or value not in (0, 1):
        return None
    return value


def parse_label(text):
    return label_of(parse_object(text))
