"""检索入口：向量 / BM25 / RRF（默认）；可选 CrossEncoder 精排。"""

from __future__ import annotations

import os

from bm25_store import ensure_bm25, search_bm25
from rerank import rerank_enabled, rerank_hits
from rrf import rrf_fuse
from store import load_chunks
from vector_store import ensure_indexed, search


def _mode() -> str:
    return (os.environ.get("FINRAG_RETRIEVE_MODE") or "rrf").strip().lower()


def _rrf_k() -> int:
    raw = (os.environ.get("FINRAG_RRF_K") or "60").strip()
    return int(raw)


def retrieve(
    problem: str,
    k: int = 5,
    mode: str | None = None,
    doc_id: str | None = None,
    rerank: bool | None = None,
) -> list[dict]:
    """返回命中列表；每项至少含 id、doc_id、page、text。

    mode: vector | bm25 | rrf | rrf_rerank（默认读 FINRAG_RETRIEVE_MODE，缺省 rrf）。
    rrf_rerank：强制 RRF 粗排 + CrossEncoder 精排（消融用）。
    doc_id: 非空则只检索该书（与 chunk.doc_id / 文件名一致）。
    rerank: None 时跟 FINRAG_RERANK；True/False 覆盖 env（rrf_rerank 恒为 True）。
    """
    scope = (doc_id or "").strip() or None
    chunks = load_chunks()
    if scope:
        scoped = [c for c in chunks if c.get("doc_id") == scope]
        if not scoped:
            return []
    ensure_indexed(chunks)
    ensure_bm25(chunks)

    use = (mode or _mode()).strip().lower()
    force_rerank = False
    if use == "rrf_rerank":
        use = "rrf"
        force_rerank = True

    if use == "vector":
        return search(problem, k=k, doc_id=scope)
    if use == "bm25":
        return search_bm25(problem, k=k, doc_id=scope)

    do_rerank = force_rerank or (rerank_enabled() if rerank is None else bool(rerank))
    # 精排时扩大粗排池；关闭精排时保持旧 pool，行为与改前一致
    pool = max(k * 4, 20) if do_rerank else max(k * 2, 10)
    fuse_n = pool if do_rerank else k
    dense = search(problem, k=pool, doc_id=scope)
    sparse = search_bm25(problem, k=pool, doc_id=scope)
    fused = rrf_fuse([dense, sparse], k=_rrf_k(), top_n=fuse_n)
    if do_rerank:
        return rerank_hits(problem, fused, top_n=k)
    return fused
