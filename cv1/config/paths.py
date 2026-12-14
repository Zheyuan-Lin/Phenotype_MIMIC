"""数据位置解析。

仓库内**不存在**任何相对数据路径。所有受限数据都住在受控区,位置由环境变量
``CV1_DATA_ROOT`` 给出。未设置时任何导入即失败 —— 这是刻意的:一个忘了设置
环境变量的脚本不应该退化成在仓库里找数据,然后悄悄写出一棵新的数据树。

方案 §4 把角色的可见性写成硬要求。这里只负责一件事:让「数据在哪」成为一个
必须显式回答的问题。
"""

from __future__ import annotations

import os
from pathlib import Path

ENV_VAR = "CV1_DATA_ROOT"

#: 受控区下的子树。每一棵的可见角色不同,见 docs/ROLES.md。
SUBTREES = {
    "raw": "按原始发布重新取得的源文件,逐文件带版本与 SHA-256",
    "derived": "住院索引、文本哈希、重复组、样本流 —— 可从 raw 重建",
    "controlled": "患者键映射、分区、暴露清单。仅保管人可读",
    "sealed": "T 的人工参考与模型预测,各自密封,锁 3 之前不得打开",
}


class DataRootNotConfigured(RuntimeError):
    """``CV1_DATA_ROOT`` 未设置或不可用。"""


def data_root() -> Path:
    """返回受控区根目录。

    Raises:
        DataRootNotConfigured: 环境变量未设置、不是绝对路径、或目录不存在。
    """
    raw = os.environ.get(ENV_VAR)
    if not raw:
        raise DataRootNotConfigured(
            f"{ENV_VAR} 未设置。受限数据不在仓库内,必须显式指向受控区,"
            f"例如 export {ENV_VAR}=~/mimic-controlled/cv1"
        )
    root = Path(raw).expanduser()
    if not root.is_absolute():
        raise DataRootNotConfigured(f"{ENV_VAR} 必须是绝对路径,收到 {raw!r}")
    if not root.is_dir():
        raise DataRootNotConfigured(f"{ENV_VAR} 指向的目录不存在: {root}")
    return root


def subtree(name: str) -> Path:
    """返回受控区下某棵子树的路径。"""
    if name not in SUBTREES:
        raise KeyError(f"未知子树 {name!r},可选: {sorted(SUBTREES)}")
    path = data_root() / name
    if not path.is_dir():
        raise DataRootNotConfigured(
            f"受控区缺少子树 {name}/ ({path})。创建它,或确认 {ENV_VAR} 指对了地方。"
        )
    return path


def repo_root() -> Path:
    """返回仓库根目录 —— 代码、模板和冻结产物所在处,**不含数据**。"""
    return Path(__file__).resolve().parents[2]
