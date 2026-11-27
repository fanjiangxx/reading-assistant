"""稀疏检索：BM25 索引。与向量库共用同一批 chunks。"""

from __future__ import annotations

import re
from typing import Any

from rank_bm25 import BM25Okapi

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


def search_bm25(query: str, k: int = 5) -> list[dict]:
    """返回 BM25 分最高的 k 条；每项含 id/doc_id/page/text/bm25_score。"""
    if _bm25 is None or not _chunks:
        return []
    scores = _bm25.get_scores(tokenize(query))
    # 取 top-k 下标
    ranked = sorted(range(len(scores)), key=lambda i: scores[i], reverse=True)[:k]
    hits: list[dict] = []
    for i in ranked:
        if scores[i] <= 0:
            continue
        c = _chunks[i]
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


def reset_bm25() -> None:
    """测试或强制重建时清空缓存。"""
    global _chunks, _bm25, _tokenized
    _chunks = None
    _bm25 = None
    _tokenized = None
