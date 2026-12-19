"""I2:只接受冻结格式的二元值。"""

import pytest

from evopheno.core import parse_label


@pytest.mark.parametrize("text,want", [
    ('{"label": 0}', 0),
    ('{"label": 1}', 1),
    ('```json\n{"label": 1}\n```', 1),          # 整段围栏是传输外壳
    ('  {"label":0}\n', 0),
    ('{"label": true}', None),                  # 布尔值
    ('{"label": "1"}', None),                   # 字符串
    ('{"label": 1.0}', None),                   # 值必须是整数
    ('{"label": 0.5}', None),
    ('{"label": null}', None),
    ('{"label": "UNKNOWN"}', None),
    ('{"label": 1, "reason": "x"}', None),      # 额外键
    ('{"label": 1, "label": 0}', None),         # 重复字段
    ('The answer is {"label": 1}', None),       # 解释文字
    ('{"label": 1} because', None),
    ('Sure:\n```json\n{"label": 1}\n```', None),
    ('', None),
    ('[1]', None),
])
def test_only_frozen_binary_format(text, want):
    assert parse_label(text) == want
