"""向量索引。import 时不加载嵌入模型；第一次 ensure_indexed / search 才创建。"""

from __future__ import annotations

import logging
import os
import threading
from contextlib import contextmanager
from pathlib import Path

from active_corpus import binding as current_corpus
from project_env import startup_environment

_ROOT = Path(__file__).resolve().parent
with startup_environment(__name__, override=True):
    from langchain_chroma import Chroma
    from langchain_core.documents import Document
    from langchain_huggingface import HuggingFaceEmbeddings

logger = logging.getLogger(__name__)

_store: Chroma | None = None
_STORE_LOCK = threading.Lock()
_PERSIST_DIR = _ROOT / "chroma_db"

_DEFAULT_MODEL = "BAAI/bge-small-zh-v1.5"
_BGE_QUERY_PREFIX = "为这个句子生成表示以用于检索相关文章："


class _QueryPrefixEmbeddings:
    """给 query 加 BGE 检索前缀；文档侧不加（BGE v1.5 的推荐用法）。"""

    def __init__(self, base: HuggingFaceEmbeddings, prefix: str) -> None:
        self._base = base
        self._prefix = prefix

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return self._base.embed_documents(texts)

    def embed_query(self, text: str) -> list[float]:
        return self._base.embed_query(self._prefix + (text or ""))


def _query_prefix(model_name: str) -> str:
    explicit = (os.getenv("FINRAG_QUERY_PREFIX") or "").strip()
    if explicit:
        return explicit
    low = model_name.lower()
    if "bge" in low and ("zh" in low or "m3" in low):
        return _BGE_QUERY_PREFIX
    return ""


def _collection_name(model_name: str) -> str:
    explicit = (os.getenv("FINRAG_CHROMA_COLLECTION") or "").strip()
    if explicit:
        return explicit
    # 换 embedding 就走新 collection：维度不同不能混写，旧库保留可回滚。
    if "bge-small-zh" in model_name.lower():
        return "finrag_chunks_bge_small_zh_v15"
    return "finrag_chunks"


def _get_store() -> Chroma:
    """惰性创建 Chroma。路径绑项目根，避免在子目录跑脚本时写出第二套库。"""
    global _store
    if _store is not None:
        return _store
    with _STORE_LOCK:
        if _store is not None:
            return _store
        model_name = (os.getenv("FINRAG_EMBEDDING_MODEL") or _DEFAULT_MODEL).strip()
        base = HuggingFaceEmbeddings(
            model_name=model_name,
            encode_kwargs={"normalize_embeddings": True},
            query_encode_kwargs={"normalize_embeddings": True},
        )
        prefix = _query_prefix(model_name)
        embeddings = _QueryPrefixEmbeddings(base, prefix) if prefix else base
        collection = _collection_name(model_name)
        logger.info(
            "向量库：model=%s collection=%s query_prefix=%s",
            model_name,
            collection,
            bool(prefix),
        )
        _store = Chroma(
            collection_name=collection,
            embedding_function=embeddings,
            persist_directory=str(_PERSIST_DIR),
        )
        return _store


def _document_rows(store: Chroma, doc_id: str) -> dict[str, dict]:
    current = store.get(where={"doc_id": doc_id}, include=["documents", "metadatas"])
    rows = {}
    for key, metadata, text in zip(
        current["ids"], current["metadatas"], current["documents"], strict=True
    ):
        if metadata["doc_id"] != doc_id:
            raise ValueError("向量索引返回了其他文档的切块。")
        rows[key] = dict(id=key, doc_id=doc_id, page=metadata["page"], text=text)
    return rows


@contextmanager
def replace_doc_chunks(doc_id: str, chunks: list[dict]):
    """仅更新本书；沿用 Chroma 的 upsert，写入成功后才移除多余旧块。"""
    store = _get_store()
    old = _document_rows(store, doc_id)
    expected = {c["id"]: {k: c[k] for k in ("id", "doc_id", "page", "text")} for c in chunks}
    if len(expected) != len(chunks) or any(c["doc_id"] != doc_id for c in chunks):
        raise ValueError("切块与文档不匹配。")
    added = add_chunks(chunks)
    stale = old.keys() - expected.keys()
    try:
        if stale:
            store.delete(ids=sorted(stale))
        if _document_rows(store, doc_id) != expected:
            raise RuntimeError("未能确认文档索引写入。")
        yield len(stale), added
    except BaseException:
        try:
            current = _document_rows(store, doc_id)
            restore = [
                row for key, row in old.items()
                if current.get(key) != row and current.get(key) == expected.get(key)
            ]
            if restore:
                add_chunks(restore)
            extra = [key for key in expected.keys() - old.keys() if current.get(key) == expected[key]]
            if extra:
                store.delete(ids=extra)
        except Exception:
            logger.exception("本书索引回滚失败，请核查索引")
        raise


def delete_doc_chunks(doc_id: str) -> int:
    """按 doc_id 删除向量库中该书的切块；返回删除条数。"""
    did = (doc_id or "").strip()
    if not did:
        return 0
    store = _get_store()
    got = store.get(where={"doc_id": did}, include=[])
    ids = list(got["ids"])
    if not ids:
        return 0
    store.delete(ids=ids)
    if store.get(where={"doc_id": did}, include=[])["ids"] != []:
        raise RuntimeError("未能确认该书的索引已删除。")
    return len(ids)


def add_chunks(chunks: list[dict]) -> int:
    """以块 ID 写入嵌入，不清空集合。返回写入条数。"""
    if not chunks:
        return 0
    store = _get_store()
    documents: list[Document] = []
    ids: list[str] = []
    for chunk in chunks:
        documents.append(
            Document(
                page_content=chunk["text"],
                metadata={
                    "id": chunk["id"],
                    "page": chunk["page"],
                    "doc_id": chunk["doc_id"],
                },
            )
        )
        ids.append(chunk["id"])
    store.add_documents(documents=documents, ids=ids)
    return len(ids)


def ensure_indexed(chunks: list[dict], rebuild: bool | None = None) -> None:
    """保证向量库与当前 chunks 一致：缺的补、多的删；rebuild 时清空重写。

    旧实现只在“库空”时写入，之后新增的书永远不会进向量库：
    BM25 能搜到，dense 搜不到，RRF 把问题掩盖成“偶尔答不好”。
    T4 的 vector-only 评测就是被这个缺口带偏的（有整本书缺失）。
    """
    if not chunks or current_corpus() is not None:
        return
    store = _get_store()
    if rebuild is None:
        rebuild = (os.environ.get("FINRAG_REBUILD_INDEX") or "").strip().lower() in (
            "1",
            "true",
            "yes",
            "on",
        )
    if rebuild:
        store.reset_collection()
        add_chunks(chunks)
        return

    existing = set(store.get(include=[])["ids"])
    incoming = {c["id"] for c in chunks}
    missing = incoming - existing
    stale = existing - incoming
    if stale:
        store.delete(ids=sorted(stale))
    if missing:
        add_chunks([c for c in chunks if c["id"] in missing])
    if missing or stale:
        logger.info("向量库自愈：补 %d 条，删 %d 条", len(missing), len(stale))


def search(
    query: str,
    k: int = 5,
    doc_id: str | None = None,
    doc_ids: list[str] | None = None,
) -> list[dict]:
    """返回带 distance 的命中。Chroma 距离越小越相似。

    doc_id / doc_ids 非空时只在这些文档的切块里搜（metadata 过滤）。
    多本用 `$in`，用于"本书 + @ 进来的书"这种显式扩范围。
    FINRAG_MAX_DISTANCE：超过该距离的命中丢弃（本项目约定）。
    本库实测：相关问句 top 距离常在约 4～9；明显乱问可到 15+。
    默认 12：挡住明显不相关，不挡同域跨公司题（拒答仍靠题型与提示词）。
    """
    raw = (os.environ.get("FINRAG_MAX_DISTANCE") or "12").strip()
    max_distance = float(raw)
    if corpus := current_corpus():
        return corpus.dense(query, k, doc_ids, doc_id, max_distance)
    kwargs: dict = {"k": k}
    scopes = [d for d in (doc_ids or []) if d]
    if scopes:
        kwargs["filter"] = {"doc_id": {"$in": scopes}} if len(scopes) > 1 else {"doc_id": scopes[0]}
    elif doc_id:
        kwargs["filter"] = {"doc_id": doc_id}
    pairs = _get_store().similarity_search_with_score(query, **kwargs)
    hits = []
    for doc, distance in pairs:
        if distance > max_distance:
            continue
        hits.append(
            {
                "id": doc.metadata["id"],
                "doc_id": doc.metadata["doc_id"],
                "page": doc.metadata["page"],
                "text": doc.page_content,
                "distance": float(distance),
            }
        )
    return hits
