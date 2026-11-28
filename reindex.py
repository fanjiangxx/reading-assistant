"""上传后强制重建切块缓存、向量库与 BM25。"""

from __future__ import annotations

from bm25_store import ensure_bm25, reset_bm25
from store import clear_chunks, load_chunks
from vector_store import ensure_indexed


def rebuild_all() -> dict:
    """清空缓存并重建索引。返回 chunk 数与文档名列表。"""
    clear_chunks()
    reset_bm25()
    chunks = load_chunks()
    ensure_indexed(chunks, rebuild=True)
    ensure_bm25(chunks, rebuild=True)
    docs = sorted({c["doc_id"] for c in chunks})
    return {"chunks": len(chunks), "docs": docs}
