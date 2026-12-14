"""提示词装载与哈希 —— 方案 §10。

**字节即契约。** 提示词的权威形式是这个目录下的 ``.txt`` 文件,不是任何代码
里的字符串字面量。这里只负责读取、校验占位符、计算 SHA-256。

P0 是主模板:零样本,每次一篇小结 + 一项定义,四项互不传递答案。
P1 只增加时间、否定和归属核对,作为**预先登记的敏感性分析** ——
P0 不因 P1 在 T 上表现较好而被替换(方案 §10)。
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path

_HERE = Path(__file__).resolve().parent

#: 用户模板必须且只能含这两个占位符。
REQUIRED_PLACEHOLDERS = ("{definition}", "{note_json}")


@dataclass(frozen=True)
class PromptTemplate:
    """一个版本的提示词,连同它的字节指纹。"""

    version: str
    system: str
    user: str

    @property
    def system_sha256(self) -> str:
        return hashlib.sha256(self.system.encode("utf-8")).hexdigest()

    @property
    def user_sha256(self) -> str:
        return hashlib.sha256(self.user.encode("utf-8")).hexdigest()

    @property
    def sha256(self) -> str:
        """整体指纹 —— 写入 ``templates/requests.csv`` 与锁 2。"""
        payload = f"{self.version}\x1f{self.system_sha256}\x1f{self.user_sha256}"
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()

    def render_user(self, *, definition: str, note_text: str) -> str:
        """装配用户消息。

        原文只做**可逆的 JSON 字符串转义**,保留段落、时间信息和否定词
        (方案 §10)。不做大小写折叠、不剥空白、不截断 —— 任何不可逆的清洗
        都会改变任务。
        """
        note_json = json.dumps(note_text, ensure_ascii=False)
        return self.user.replace("{definition}", definition).replace(
            "{note_json}", note_json
        )


def _read(name: str) -> str:
    path = _HERE / name
    if not path.is_file():
        raise FileNotFoundError(f"提示词文件缺失: {path}")
    return path.read_text(encoding="utf-8")


def load(version: str = "P0") -> PromptTemplate:
    """装载 P0 或 P1,并校验占位符完整。"""
    v = version.upper()
    if v not in ("P0", "P1"):
        raise ValueError(f"未知提示词版本 {version!r},只有 P0 与 P1")
    tpl = PromptTemplate(
        version=v,
        system=_read(f"{v.lower()}_system.txt"),
        user=_read(f"{v.lower()}_user.txt"),
    )
    missing = [p for p in REQUIRED_PLACEHOLDERS if p not in tpl.user]
    if missing:
        raise ValueError(f"{v} 的用户模板缺少占位符 {missing}")
    return tpl


def fingerprints() -> dict[str, dict[str, str]]:
    """两个版本的全部哈希 —— 供锁 2 签署与报表引用。"""
    out = {}
    for v in ("P0", "P1"):
        t = load(v)
        out[v] = {
            "system_sha256": t.system_sha256,
            "user_sha256": t.user_sha256,
            "combined_sha256": t.sha256,
            "system_bytes": str(len(t.system.encode("utf-8"))),
            "user_bytes": str(len(t.user.encode("utf-8"))),
        }
    return out
