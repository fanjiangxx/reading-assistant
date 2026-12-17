"""索引重建：上传默认增量；强制全量仍走 rebuild_all。"""

from __future__ import annotations

import functools
import logging
import threading
from pathlib import Path

from bm25_store import ensure_bm25, reset_bm25
from ingest_pdf import ingest_path, list_data_files
from store import clear_chunks, drop_doc_from_cache, load_chunks
from upload_stage import UploadStage
from vector_store import delete_doc_chunks, ensure_indexed, replace_doc_chunks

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
    chunks = load_chunks(enhance=True)
    ensure_indexed(chunks, rebuild=True)
    ensure_bm25(chunks, rebuild=True)
    docs = sorted({c["doc_id"] for c in chunks})
    return {"chunks": len(chunks), "docs": docs, "mode": "full"}


@_serialized
def upsert_document(path: str | Path) -> dict:
    """维护与历史任务只重新索引，不持有源文件或备份的处置权。"""
    source = Path(path)
    return _index(source, source.name)


@_serialized
def index_upload(stage: UploadStage) -> dict:
    try:
        stage.check()
        current = _resolve_library_file(stage.dest.name)
        if current is not None and current != stage.dest:
            raise ValueError("同名文件位于不同位置。")
        return _index(stage.path, stage.dest.name, stage)
    except BaseException:
        try:
            stage.discard()
        except (OSError, ValueError):
            logger.warning("暂存归属未确认或清理失败，保留现场")
        raise


def _index(source: Path, doc_id: str, stage: UploadStage | None = None) -> dict:
    new_chunks = ingest_path(source)
    if not new_chunks or any(c["doc_id"] != doc_id for c in new_chunks):
        raise ValueError("未能正确解析该文件。")
    clear_chunks()
    try:
        existing = load_chunks()
    except FileNotFoundError:
        if any(p.name != doc_id for p in list_data_files(_DATA_DIR)):
            raise
        existing = []
    all_chunks = [c for c in existing if c["doc_id"] != doc_id] + new_chunks
    docs = sorted({c["doc_id"] for c in all_chunks})
    if stage:
        stage.check()
    try:
        ensure_bm25(all_chunks, rebuild=True)
        with replace_doc_chunks(doc_id, new_chunks) as (deleted, added):
            if stage:
                stage.publish()
    except BaseException:
        reset_bm25()
        raise
    clear_chunks()
    return {
        "doc_id": doc_id,
        "added_chunks": added,
        "deleted_chunks": deleted,
        "chunks": len(all_chunks),
        "docs": docs,
        "mode": "incremental",
    }


def _resolve_library_file(doc_id: str) -> Path | None:
    root = _DATA_DIR.resolve()
    found = None
    for path in list_data_files(root):
        if path.name != doc_id:
            continue
        if path.resolve() != path or not path.is_relative_to(root):
            raise ValueError("不能删除链接指向的文件。")
        if found is not None:
            raise ValueError("存在同名文件，无法确定删除目标。")
        found = path
    return found


def _identity(path: Path) -> tuple[int, int, int, int]:
    stat = path.stat(follow_symlinks=False)
    return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns


@_serialized
def remove_document(doc_id: str) -> dict:
    """明确删除单书。仅在本书索引操作成功后移除原件。"""
    want = (doc_id or "").strip()
    if not want or want in {".", ".."} or any(c in want for c in "/\\:"):
        raise ValueError("请提供有效书名。")
    path = _resolve_library_file(want)
    original = _identity(path) if path else None
    try:
        remaining = drop_doc_from_cache(want)
        if remaining is None:
            chunks = load_chunks() if any(p != path for p in list_data_files(_DATA_DIR)) else []
            remaining = [c for c in chunks if c["doc_id"] != want]
        ensure_bm25(remaining, rebuild=True)
        deleted = delete_doc_chunks(want)
        if path is not None:
            if _identity(path) != original:
                raise RuntimeError("文件已变更，请核对后再删除。")
            path.unlink()
        elif not deleted:
            raise FileNotFoundError(f"书库中没有：{want}")
    except BaseException:
        clear_chunks()
        reset_bm25()
        raise

    return {
        "doc_id": want,
        "deleted_chunks": deleted,
        "removed_file": path is not None,
        "chunks": len(remaining),
        "docs": sorted({c["doc_id"] for c in remaining}),
        "mode": "remove",
    }


def prepare_generation(candidate, path: Path):
    """Use the existing parser without changing the live sparse index or preview cache."""
    from bm25_store import tokenize
    from catalog_versions import canonical
    from pdf_input import private_parse
    from publication_draft import extracted

    with private_parse(candidate, path) as artifacts:
        chunks = ingest_path(path, doc_id=candidate.request.doc_id)
    if not chunks or any(c["doc_id"] != candidate.request.doc_id for c in chunks):
        raise ValueError("未能正确解析该文件")
    extracted(candidate, chunks, artifacts)
    artifacts["bm25"] = canonical([tokenize(c["text"]) for c in chunks]).encode()
    return chunks, artifacts


def open_publications(root: Path, client, *, collection: str, collection_id: str,
                      embeddings, signature: str, dimension: int, parser: str,
                      workspace=None, cold_reader=None, legacy_manifests=()):
    """Wire one explicit, isolated publishing environment for the API, worker and maintenance."""
    from catalog_service import Publications
    from catalog_vectors import GenerationIndex
    from catalog_versions import canonical
    from ingest_pdf import chunk_settings
    from job_state import digest

    if not parser.strip():
        raise ValueError("缺少解析器版本")
    index = GenerationIndex(client, collection, collection_id, embeddings, signature, dimension)
    return Publications(root, index, digest(canonical([parser, chunk_settings()])),
                        workspace=workspace, cold_reader=cold_reader, legacy_manifests=legacy_manifests)
