"""检索入口：向量 / BM25 / RRF（默认）。"""

from __future__ import annotations

import os

from bm25_store import ensure_bm25, search_bm25
from rrf import rrf_fuse
from store import load_chunks
from vector_store import ensure_indexed, search


def _mode() -> str:
    return (os.environ.get("FINRAG_RETRIEVE_MODE") or "rrf").strip().lower()


def _rrf_k() -> int:
    raw = (os.environ.get("FINRAG_RRF_K") or "60").strip()
    return int(raw)


def retrieve(problem: str, k: int = 5, mode: str | None = None) -> list[dict]:
    """返回命中列表；每项至少含 id、doc_id、page、text。

    mode: vector | bm25 | rrf（默认读 FINRAG_RETRIEVE_MODE，缺省 rrf）。
    """
    chunks = load_chunks()
    ensure_indexed(chunks)
    ensure_bm25(chunks)

    use = (mode or _mode()).strip().lower()
    if use == "vector":
        return search(problem, k=k)
    if use == "bm25":
        return search_bm25(problem, k=k)

    # rrf：两路各取更多候选再融合，最后截断到 k
    pool = max(k * 2, 10)
    dense = search(problem, k=pool)
    sparse = search_bm25(problem, k=pool)
    return rrf_fuse([dense, sparse], k=_rrf_k(), top_n=k)
