"""检索范围的契约：范围只能由调用方显式给出，且必须同时约束向量与 BM25。

背景（2026-12-10）：用户在单书会话里提问，却收到别的书的内容。
根因之一是"范围"在不同层各说各话——所以这里直接把约定钉死。
"""

from __future__ import annotations

import retrieve as R

CHUNKS = [
    {"id": "a_1", "doc_id": "A.epub", "page": 1, "text": "甲"},
    {"id": "b_1", "doc_id": "B.epub", "page": 1, "text": "乙"},
]


def _patch(monkeypatch):
    seen: dict[str, object] = {}
    monkeypatch.setattr(R, "rerank_enabled", lambda: False)
    monkeypatch.setattr(R, "load_chunks", lambda: list(CHUNKS))
    monkeypatch.setattr(R, "ensure_indexed", lambda chunks: None)
    monkeypatch.setattr(R, "ensure_bm25", lambda chunks: None)

    def fake_search(query, k=5, doc_id=None, doc_ids=None):
        seen["dense"] = doc_ids
        return [{"id": "a_1", "doc_id": "A.epub", "page": 1, "text": "甲", "distance": 0.2}]

    def fake_bm25(query, k=5, doc_id=None, doc_ids=None):
        seen["sparse"] = doc_ids
        return [{"id": "a_1", "doc_id": "A.epub", "page": 1, "text": "甲", "bm25_score": 50.0}]

    monkeypatch.setattr(R, "search", fake_search)
    monkeypatch.setattr(R, "search_bm25", fake_bm25)
    return seen


def test_scope_reaches_both_retrievers(monkeypatch):
    seen = _patch(monkeypatch)
    R.retrieve("问题", doc_ids=["A.epub", "B.epub"])
    assert seen["dense"] == ["A.epub", "B.epub"]
    assert seen["sparse"] == ["A.epub", "B.epub"]


def test_unknown_doc_is_dropped(monkeypatch):
    seen = _patch(monkeypatch)
    R.retrieve("问题", doc_ids=["A.epub", "不存在.epub"])
    assert seen["dense"] == ["A.epub"]


def test_single_book_still_scoped(monkeypatch):
    seen = _patch(monkeypatch)
    R.retrieve("问题", doc_id="B.epub")
    assert seen["dense"] == ["B.epub"]


def test_gate_is_skipped_when_scope_given(monkeypatch):
    """有范围时不许拿全库阈值把精确命中判成"书外"。"""
    _patch(monkeypatch)

    def weak_dense(query, k=5, doc_id=None, doc_ids=None):
        return [{"id": "a_1", "doc_id": "A.epub", "page": 1, "text": "甲", "distance": 1.2}]

    def weak_bm25(query, k=5, doc_id=None, doc_ids=None):
        return [{"id": "a_1", "doc_id": "A.epub", "page": 1, "text": "甲", "bm25_score": 5.0}]

    monkeypatch.setattr(R, "search", weak_dense)
    monkeypatch.setattr(R, "search_bm25", weak_bm25)
    assert R.retrieve("问题", doc_id="A.epub"), "有范围时不应被库外闸门拦下"


def test_gate_still_applies_without_scope(monkeypatch):
    """没有范围时保留全库闸门，挡住明显库外的问题。"""
    _patch(monkeypatch)

    def weak_dense(query, k=5, doc_id=None, doc_ids=None):
        return [{"id": "a_1", "doc_id": "A.epub", "page": 1, "text": "甲", "distance": 1.2}]

    def weak_bm25(query, k=5, doc_id=None, doc_ids=None):
        return [{"id": "a_1", "doc_id": "A.epub", "page": 1, "text": "甲", "bm25_score": 5.0}]

    monkeypatch.setattr(R, "search", weak_dense)
    monkeypatch.setattr(R, "search_bm25", weak_bm25)
    assert R.retrieve("问题") == []