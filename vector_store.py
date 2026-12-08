"""向量索引。import 时不加载嵌入模型；第一次 ensure_indexed / search 才创建。"""

from __future__ import annotations

import logging
import os
import shutil
import threading
from pathlib import Path

from dotenv import load_dotenv

_ROOT = Path(__file__).resolve().parent
load_dotenv(_ROOT / ".env", override=True)

from langchain_chroma import Chroma
from langchain_core.documents import Document
from langchain_huggingface import HuggingFaceEmbeddings

logger = logging.getLogger(__name__)

_store: Chroma | None = None
_STORE_LOCK = threading.Lock()
_PERSIST_DIR = _ROOT / "chroma_db"


def _get_store() -> Chroma:
    """惰性创建 Chroma。路径绑项目根，避免在子目录跑脚本时写出第二套库。"""
    global _store
    if _store is not None:
        return _store
    with _STORE_LOCK:
        if _store is not None:
            return _store
        model_name = (
            os.getenv("FINRAG_EMBEDDING_MODEL")
            or "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"
        ).strip()
        embeddings = HuggingFaceEmbeddings(model_name=model_name)
        _store = Chroma(
            collection_name="finrag_chunks",
            embedding_function=embeddings,
            persist_directory=str(_PERSIST_DIR),
        )
        return _store


def wipe_persist_dir() -> None:
    """丢掉损坏的 Chroma 落盘目录并清空进程内句柄；下次 _get_store 会建空库。"""
    global _store
    with _STORE_LOCK:
        _store = None
    if _PERSIST_DIR.exists():
        shutil.rmtree(_PERSIST_DIR, ignore_errors=True)
        logger.warning("已清除损坏的 chroma_db：%s", _PERSIST_DIR)


def delete_doc_chunks(doc_id: str) -> int:
    """按 doc_id 删除向量库中该书的切块；返回删除条数。用于增量 upsert 前清旧版。"""
    did = (doc_id or "").strip()
    if not did:
        return 0
    store = _get_store()
    got = store.get(where={"doc_id": did}, include=[])
    ids = list(got.get("ids") or [])
    if not ids:
        return 0
    store.delete(ids=ids)
    return len(ids)


def add_chunks(chunks: list[dict]) -> int:
    """只追加嵌入，不清空集合。返回写入条数。"""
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
    T4 的 vector-only 评测就是被这个缺口带偏的（精力管理/面试金典整本缺失）。
    """
    if not chunks:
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


def search(query: str, k: int = 5, doc_id: str | None = None) -> list[dict]:
    """返回带 distance 的命中。Chroma 距离越小越相似。

    doc_id 非空时只在该文档的切块里搜（metadata 过滤）。
    FINRAG_MAX_DISTANCE：超过该距离的命中丢弃（本项目约定）。
    本库实测：相关问句 top 距离常在约 4～9；明显乱问可到 15+。
    默认 12：挡住明显不相关，不挡同域跨公司题（拒答仍靠题型与提示词）。
    """
    raw = (os.environ.get("FINRAG_MAX_DISTANCE") or "12").strip()
    max_distance = float(raw)
    kwargs: dict = {"k": k}
    if doc_id:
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
