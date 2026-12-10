"""检索入口：向量 / BM25 / RRF（默认）；可选 CrossEncoder 精排。"""

from __future__ import annotations

import os

from bm25_store import ensure_bm25, search_bm25
from rerank import rerank_enabled, rerank_hits
from retrieval_gate import looks_out_of_scope
from rrf import rrf_fuse
from store import load_chunks
from vector_store import ensure_indexed, search


def _mode() -> str:
    return (os.environ.get("FINRAG_RETRIEVE_MODE") or "rrf").strip().lower()


def _rrf_k() -> int:
    raw = (os.environ.get("FINRAG_RRF_K") or "60").strip()
    return int(raw)


def _lexical_anchor() -> float:
    """精排“保底”线：BM25 top 分高于它，就保证这条精确命中进最终证据。

    动机：q029 的答案埋在“担保表 + 委托理财”长块尾部，精排把这条 BM25 第 1
    名排到 5 名外，模型只看到担保表就拒答。精确词/编号命中不该被精排全丢掉。
    """
    raw = (os.environ.get("FINRAG_LEXICAL_ANCHOR") or "40").strip()
    return float(raw)


def near_miss_hits(problem: str, doc_id: str | None = None, n: int = 2) -> list[dict]:
    """拒答时给用户看的"书里最接近的段落"：不过库外闸门，只取向量最近几条。

    场景：用户用的词和书里的说法对不上（问"哈希表"、书里叫"散列表"），
    闸门会判库外、直接拒答，用户连"书里到底有没有"都看不到。
    这里只作为**参考**返回，不参与生成、不计入引用、不改变拒答结论。
    """
    scope = (doc_id or "").strip() or None
    chunks = load_chunks()
    if scope and not any(c.get("doc_id") == scope for c in chunks):
        return []
    ensure_indexed(chunks)
    ensure_bm25(chunks)
    dense = search(problem, k=max(n, 3), doc_id=scope)
    return [
        {
            "id": hit.get("id"),
            "doc_id": hit.get("doc_id"),
            "page": hit.get("page"),
            "text": hit.get("text") or "",
        }
        for hit in dense[:n]
    ]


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
    # 库外问题：dense 没有相近段落、BM25 也只是字面蹭到 → 直接判无证据，
    # 不把 5 条无关片段塞给模型，也不让拒答分支永远走不到。
    if looks_out_of_scope(dense, sparse):
        return []
    fused = rrf_fuse([dense, sparse], k=_rrf_k(), top_n=fuse_n)
    if do_rerank:
        ranked = rerank_hits(problem, fused, top_n=k)
        # 保底：BM25 很强的精确命中如果被精排挤出 top-k，用最后一名换回来。
        if sparse:
            best = max(sparse, key=lambda h: float(h.get("bm25_score") or 0.0))
            best_score = float(best.get("bm25_score") or 0.0)
            if best_score >= _lexical_anchor() and best["id"] not in {
                h["id"] for h in ranked
            }:
                ranked = ranked[: max(1, k - 1)] + [dict(best)]
        return ranked
    return fused
