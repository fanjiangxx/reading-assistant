"""稀疏检索：BM25 索引。与向量库共用同一批 chunks。"""

from __future__ import annotations

import re
from typing import Any

from rank_bm25 import BM25Okapi

from active_corpus import current as current_corpus

_chunks: list[dict] | None = None
_bm25: BM25Okapi | None = None
_tokenized: list[list[str]] | None = None

_TOKEN_RE = re.compile(r"[\u4e00-\u9fff]|[a-z0-9]+(?:\.[a-z0-9]+)?%?", re.I)


def tokenize(text: str) -> list[str]:
    """中文按字、英文/数字按词；小写。不依赖 jieba，够做关键词召回。"""
    return _TOKEN_RE.findall((text or "").lower())


def ensure_bm25(chunks: list[dict], rebuild: bool = False) -> None:
    """按当前 chunks 建/复用 BM25。rebuild=True 或语料变了则重建。"""
    global _chunks, _bm25, _tokenized
    if current_corpus() is not None:
        return
    if (
        not rebuild
        and _bm25 is not None
        and _chunks is not None
        and len(_chunks) == len(chunks)
        and _chunks
        and chunks
        and _chunks[0].get("id") == chunks[0].get("id")
        and _chunks[-1].get("id") == chunks[-1].get("id")
    ):
        return
    _chunks = list(chunks)
    _tokenized = [tokenize(c.get("text") or "") for c in _chunks]
    _bm25 = BM25Okapi(_tokenized) if _tokenized else None


def _hits_from_scores(
    chunks: list[dict],
    scores: Any,
    k: int,
) -> list[dict]:
    ranked = sorted(range(len(scores)), key=lambda i: scores[i], reverse=True)[:k]
    hits: list[dict] = []
    for i in ranked:
        if scores[i] <= 0:
            continue
        c = chunks[i]
        hits.append(
            {
                "id": c["id"],
                "doc_id": c["doc_id"],
                "page": c["page"],
                "text": c["text"],
                "bm25_score": float(scores[i]),
            }
        )
    return hits


def search_bm25(
    query: str,
    k: int = 5,
    doc_id: str | None = None,
    doc_ids: list[str] | None = None,
) -> list[dict]:
    """返回 BM25 分最高的 k 条；每项含 id/doc_id/page/text/bm25_score。

    doc_id / doc_ids 非空时只在这些文档的切块子集上临时打分，不改动进程内全库 BM25 缓存。
    """
    scopes = {d for d in (doc_ids or []) if d}
    if not scopes and doc_id:
        scopes = {doc_id}
    if corpus := current_corpus():
        names = corpus.scope(doc_ids, doc_id)
        rows = [c for c in corpus.rows() if c["doc_id"] in names]
        return _scored(rows, query, k)
    if scopes:
        if not _chunks:
            return []
        scoped = [c for c in _chunks if c.get("doc_id") in scopes]
        return _scored(scoped, query, k)

    if _bm25 is None or not _chunks:
        return []
    return _hits_from_scores(_chunks, _bm25.get_scores(tokenize(query)), k)


def _scored(rows, query, k):
    if not rows:
        return []
    index = BM25Okapi([tokenize(c.get("text") or "") for c in rows])
    return _hits_from_scores(rows, index.get_scores(tokenize(query)), k)


def rank_local(rows, query, k):
    """Rank only the supplied public rows, including one-document collections."""
    matches = _scored(rows, query, k)
    if matches:
        return matches
    # BM25 IDF can be nonpositive for every term in a tiny collection.
    words = set(tokenize(query))
    return _hits_from_scores(rows, [len(words.intersection(tokenize(row["text"]))) for row in rows], k)


def reset_bm25() -> None:
    """测试或强制重建时清空缓存。"""
    global _chunks, _bm25, _tokenized
    _chunks = None
    _bm25 = None
    _tokenized = None
