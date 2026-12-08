"""文档元数据：MySQL 为主，文件扫描为降级。

doc_id 与前端路由一致（就是书名/文件名），这样 /library 与 /book 用的是同一把钥匙。
数据库不可用时，读走目录扫描，写直接丢弃——行为与加数据库之前完全一致。
"""

from __future__ import annotations

import logging
from typing import Any

import cache
from db import cursor

logger = logging.getLogger(__name__)


def record(
    doc_id: str,
    filename: str,
    suffix: str = "",
    size_bytes: int = 0,
    chunk_count: int = 0,
    status: str = "ready",
) -> bool:
    """登记一本书（上传成功后调用）。返回是否真的写进库。"""
    name = (doc_id or "").strip()
    if not name:
        return False
    # 书库列表短缓存必须跟着元数据走，否则上传/重建后看到旧书单。
    cache.delete(cache.LIBRARY_KEY)
    with cursor() as cur:
        if cur is None:
            return False
        try:
            cur.execute(
                """
                INSERT INTO documents (doc_id, filename, suffix, size_bytes, chunk_count, status)
                VALUES (%s, %s, %s, %s, %s, %s)
                ON DUPLICATE KEY UPDATE
                  filename    = VALUES(filename),
                  suffix      = VALUES(suffix),
                  size_bytes  = VALUES(size_bytes),
                  chunk_count = VALUES(chunk_count),
                  status      = VALUES(status),
                  updated_at  = CURRENT_TIMESTAMP
                """,
                (name, filename or name, suffix or "", int(size_bytes or 0), int(chunk_count or 0), status),
            )
            return True
        except Exception:  # noqa: BLE001
            logger.exception("写 documents 失败：%s", name)
            return False


def rows() -> dict[str, dict[str, Any]]:
    """全部文档元数据，按 doc_id 建索引。库不可用返回空字典。"""
    out: dict[str, dict[str, Any]] = {}
    with cursor() as cur:
        if cur is None:
            return out
        try:
            cur.execute(
                "SELECT doc_id, filename, suffix, size_bytes, chunk_count, status, updated_at "
                "FROM documents"
            )
            for doc_id, filename, suffix, size, chunks, st, updated in cur.fetchall():
                out[doc_id] = {
                    "filename": filename,
                    "suffix": suffix,
                    "size_bytes": int(size or 0),
                    "chunk_count": int(chunks or 0),
                    "status": st,
                    "updated_at": updated.strftime("%Y-%m-%d %H:%M:%S") if updated else "",
                }
        except Exception:  # noqa: BLE001
            logger.exception("读 documents 失败")
    return out


def delete(doc_id: str) -> bool:
    """删一本书的元数据。"""
    name = (doc_id or "").strip()
    if not name:
        return False
    cache.delete(cache.LIBRARY_KEY)
    with cursor() as cur:
        if cur is None:
            return False
        try:
            cur.execute("DELETE FROM documents WHERE doc_id = %s", (name,))
            return True
        except Exception:  # noqa: BLE001
            logger.exception("删 documents 失败：%s", name)
            return False