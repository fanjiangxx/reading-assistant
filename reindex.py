"""索引重建：上传默认增量；强制全量仍走 rebuild_all。"""

from __future__ import annotations

import functools
import logging
import threading
from pathlib import Path

from bm25_store import ensure_bm25, reset_bm25
from file_guard import backup_existing, backup_path, drop_backup, restore_backup
from ingest_pdf import ingest_path, list_data_files
from store import clear_chunks, drop_doc_from_cache, load_chunks
from vector_store import (
    add_chunks,
    delete_doc_chunks,
    ensure_indexed,
    wipe_persist_dir,
)

logger = logging.getLogger(__name__)

_ROOT = Path(__file__).resolve().parent
_DATA_DIR = _ROOT / "data"

# 写操作串行化：上传、删除、全量重建都会动向量库 + 内存切块 + BM25，
# 两个请求同时进来会互相踩（删到一半又被重嵌、BM25 用半截数据重建）。
# 读（问答/书库列表）不加锁：每次请求各自取快照，影响可接受。
_WRITE_LOCK = threading.Lock()


def _serialized(fn):
    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        with _WRITE_LOCK:
            return fn(*args, **kwargs)

    return wrapper


@_serialized
def rebuild_all() -> dict:
    """清空切块缓存与向量库并全量重嵌。切块规则/模型变更或怀疑索引脏时用。"""
    clear_chunks()
    reset_bm25()
    chunks = load_chunks()
    ensure_indexed(chunks, rebuild=True)
    ensure_bm25(chunks, rebuild=True)
    docs = sorted({c["doc_id"] for c in chunks})
    return {"chunks": len(chunks), "docs": docs, "mode": "full"}


@_serialized
def upsert_document(path: str | Path) -> dict:
    """增量：只切块并嵌入该文件；同 doc_id 先删旧向量再写入。

    BM25 无持久库，用全量切块在内存重建（远便宜于重嵌全部向量）。
    """
    file_path = Path(path)
    had_backup = backup_path(file_path).exists()
    try:
        new_chunks = ingest_path(file_path)
        if not new_chunks:
            raise ValueError(f"未能从文件切出内容：{file_path.name}")
        doc_id = str(new_chunks[0]["doc_id"])
        deleted = delete_doc_chunks(doc_id)
        added = add_chunks(new_chunks)
        clear_chunks()
        all_chunks = load_chunks()
        ensure_bm25(all_chunks, rebuild=True)
    except Exception:
        if had_backup:
            # 旧书原样回来；旧向量即使已被删，下一次检索会按差集自愈。
            restore_backup(file_path)
            logger.warning("索引失败，已还原同名旧书：%s", file_path.name)
        else:
            file_path.unlink(missing_ok=True)  # 新书失败，不留半本
        raise
    drop_backup(file_path)
    docs = sorted({c["doc_id"] for c in all_chunks})
    return {
        "doc_id": doc_id,
        "added_chunks": added,
        "deleted_chunks": deleted,
        "chunks": len(all_chunks),
        "docs": docs,
        "mode": "incremental",
    }


def _resolve_library_file(doc_id: str) -> Path | None:
    """按文件名在 data/（含 uploads，不含 notes）定位书；找不到返回 None。"""
    want = (doc_id or "").strip()
    if not want or want in (".", "..") or "/" in want or "\\" in want:
        return None
    data_root = _DATA_DIR.resolve()
    for path in list_data_files(data_root):
        if path.name != want:
            continue
        resolved = path.resolve()
        try:
            resolved.relative_to(data_root)
        except ValueError:
            continue
        return resolved
    return None


@_serialized
def remove_document(doc_id: str) -> dict:
    """删一书：向量块 + 磁盘文件 + 内存切块缓存，再重建 BM25。不重嵌其它书。

    Chroma HNSW 损坏时：仍删文件，wipe 向量库后按剩余书全量重嵌，避免 DELETE 假死。
    """
    want = (doc_id or "").strip()
    if not want:
        raise ValueError("请提供 doc_id（书名）。")
    path = _resolve_library_file(want)
    if path is None:
        # 仍可能有孤儿向量；继续尽量清
        pass

    deleted_chunks = 0
    chroma_broken = False
    try:
        deleted_chunks = delete_doc_chunks(want)
    except Exception as exc:
        chroma_broken = True
        logger.exception("按 doc 删向量失败，将重建向量库：%s", exc)

    removed_file = False
    if path is not None and path.is_file():
        path.unlink()
        removed_file = True
    if path is None and deleted_chunks == 0:
        raise FileNotFoundError(f"书库中没有：{want}")

    all_chunks = drop_doc_from_cache(want)
    if all_chunks is None:
        clear_chunks()
        try:
            all_chunks = load_chunks()
        except FileNotFoundError:
            all_chunks = []

    if chroma_broken:
        wipe_persist_dir()
        if all_chunks:
            ensure_indexed(all_chunks, rebuild=True)
        ensure_bm25(all_chunks, rebuild=True)
        mode = "remove_rebuilt"
    else:
        ensure_bm25(all_chunks, rebuild=True)
        mode = "remove"

    docs = sorted({c["doc_id"] for c in all_chunks})
    return {
        "doc_id": want,
        "deleted_chunks": deleted_chunks,
        "removed_file": removed_file,
        "chunks": len(all_chunks),
        "docs": docs,
        "mode": mode,
    }
