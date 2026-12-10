"""同名文件的“覆盖前备份 / 失败还原”。

单独成模块的原因：它必须能被单测直接 import，而 `reindex` 会牵出
vector_store → sentence-transformers → torch，跑一次测试要几十秒。
这里只依赖标准库，测试与上传路径共用同一份逻辑。
"""

from __future__ import annotations

import os
from pathlib import Path

# 备份后缀：`.bak` 不在可入库后缀里，不会被 list_data_files 当成书。
BACKUP_SUFFIX = ".bak"


def backup_path(path: str | Path) -> Path:
    file_path = Path(path)
    return file_path.with_name(file_path.name + BACKUP_SUFFIX)


def backup_existing(path: str | Path) -> Path | None:
    """把已存在的同名文件挪到 .bak 并返回备份路径；没有旧文件返回 None。"""
    file_path = Path(path)
    bak = backup_path(file_path)
    if bak.exists():
        bak.unlink(missing_ok=True)
    if file_path.exists():
        os.replace(file_path, bak)
        return bak
    return None


def restore_backup(path: str | Path) -> bool:
    """有 .bak 就还原（幂等：没有备份时什么都不做）。"""
    file_path = Path(path)
    bak = backup_path(file_path)
    if bak.exists():
        os.replace(bak, file_path)
        return True
    return False


def drop_backup(path: str | Path) -> None:
    """索引成功后丢弃备份。"""
    backup_path(path).unlink(missing_ok=True)