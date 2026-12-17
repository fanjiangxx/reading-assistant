"""检索入口：向量 / BM25 / RRF（默认）；可选 CrossEncoder 精排。"""

from __future__ import annotations

import os

from bm25_store import ensure_bm25, search_bm25
from rerank import rerank_enabled, rerank_hits
from retrieval_gate import looks_out_of_scope
from rrf import rrf_fuse
from source_identity import key
from store import load_chunks
from vector_store import ensure_indexed, search


def _mode() -> str:
    return (os.environ.get("FINRAG_RETRIEVE_MODE") or "rrf").strip().lower()


def _rrf_k() -> int:
    raw = (os.environ.get("FINRAG_RRF_K") or "60").strip()
    return int(raw)


def _lexical_anchor() -> float:
    """BM25 首条命中超过此分数时保留在最终证据中。"""
    raw = (os.environ.get("FINRAG_LEXICAL_ANCHOR") or "40").strip()
    return float(raw)


def near_miss_hits(
    problem: str,
    doc_id: str | None = None,
    n: int = 2,
    doc_ids: list[str] | None = None,
) -> list[dict]:
    """拒答时给用户看的"书里最接近的段落"：不过库外闸门，只取向量最近几条。

    场景：用户用的词和书里的说法对不上（问"哈希表"、书里叫"散列表"），
    闸门会判库外、直接拒答，用户连"书里到底有没有"都看不到。
    这里只作为**参考**返回，不参与生成、不计入引用、不改变拒答结论。
    范围内检索：doc_ids 优先，其次 doc_id；都没有则全库。
    """
    if n <= 0 or _mode() == "bm25":
        return []
    scopes = [d for d in (doc_ids or []) if d]
    scope = (doc_id or "").strip() or None
    chunks = load_chunks()
    if scopes:
        present = {c.get("doc_id") for c in chunks}
        scopes = [d for d in scopes if d in present]
        if not scopes:
            return []
    elif scope and not any(c.get("doc_id") == scope for c in chunks):
        return []
    ensure_indexed(chunks)
    dense = search(problem, k=max(n, 3), doc_ids=scopes or None, doc_id=scope)
    return [
        {
            "id": hit.get("id"),
            "doc_id": hit.get("doc_id"),
            "page": hit.get("page"),
            "text": hit.get("text") or "",
        }
        for hit in dense[:n]
    ]


def _unique(hits):
    seen = set()
    rows = []
    for hit in hits:
        loc = key(hit)
        if loc not in seen:
            rows.append(hit)
            seen.add(loc)
    return rows


def _rank(problem, fused, sparse, k, trace):
    if trace is not None:
        trace["rerank_attempted"] = bool(fused and problem.strip())
    ranked = rerank_hits(problem, fused, top_n=k)
    if trace is not None:
        trace["reranked"] = trace["rerank_attempted"]
    if sparse:
        best = max(sparse, key=lambda h: float(h.get("bm25_score") or 0.0))
        if float(best.get("bm25_score") or 0.0) >= _lexical_anchor() and key(best) not in {key(h) for h in ranked}:
            ranked = ranked[:k - 1] + [dict(best)]
            if trace is not None:
                trace["anchor_replaced"] = True
    return ranked


def retrieve(
    problem: str,
    k: int = 5,
    mode: str | None = None,
    doc_id: str | None = None,
    rerank: bool | None = None,
    doc_ids: list[str] | None = None,
    *,
    trace: dict | None = None,
) -> list[dict]:
    """返回命中列表；每项至少含 id、doc_id、page、text。

    mode: vector | bm25 | rrf | rrf_rerank（默认读 FINRAG_RETRIEVE_MODE，缺省 rrf）。
    rrf_rerank：强制 RRF 粗排 + CrossEncoder 精排（消融用）。
    doc_id: 非空则只检索该书（与 chunk.doc_id / 文件名一致）。
    doc_ids: 非空则检索这几本（"本书 + 显式加入的书"），优先于 doc_id。
    rerank: None 时跟 FINRAG_RERANK；True/False 覆盖 env（rrf_rerank 恒为 True）。
    """
    if k <= 0:
        return []
    use = (mode or _mode()).strip().lower()
    hybrid = use not in ("bm25", "vector")
    do_rerank = hybrid and (use == "rrf_rerank" or (rerank_enabled() if rerank is None else bool(rerank)))
    if trace is not None:
        trace.update(mode=("rrf_rerank" if do_rerank else "rrf") if hybrid else use,
                     rerank_attempted=False, reranked=False, anchor_replaced=False)

    scope = (doc_id or "").strip() or None
    scopes = [d for d in (doc_ids or []) if d] or ([scope] if scope else [])
    chunks = load_chunks()
    if scopes:
        present = {c.get("doc_id") for c in chunks}
        scopes = [d for d in scopes if d in present]
        if not scopes:
            return []
    if use != "bm25":
        ensure_indexed(chunks)
    if use != "vector":
        ensure_bm25(chunks)

    if not hybrid:
        lookup = search if use == "vector" else search_bm25
        return _unique(lookup(problem, k=k, doc_ids=scopes or None))[:k]

    pool = max(k * 4, 20) if do_rerank else max(k * 2, 10)
    dense = _unique(search(problem, k=pool, doc_ids=scopes or None))
    sparse = _unique(search_bm25(problem, k=pool, doc_ids=scopes or None))
    # 库外闸门按全库 BM25 分数标定，只在未限定书目时启用。
    if not scopes and looks_out_of_scope(dense, sparse):
        return []
    fused = rrf_fuse([dense, sparse], k=_rrf_k(), top_n=pool if do_rerank else k)
    return _rank(problem, fused, sparse, k, trace) if do_rerank else fused
