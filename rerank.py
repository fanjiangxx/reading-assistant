"""本地 CrossEncoder 精排（RRF 粗排之后）。

官方口径：宽召回再 rerank
https://docs.langchain.com/oss/python/langchain/retrieval-optimization#rerank-retrieved-documents
本地实现用 sentence-transformers CrossEncoder（不做 Cohere 付费云）。
默认模型：cross-encoder/mmarco-mMiniLMv2-L12-H384-v1（多语，含中文场景）。
"""

from __future__ import annotations

import logging
import math
import os
import threading
from collections.abc import Mapping, Sequence
from numbers import Real
from typing import Any

logger = logging.getLogger(__name__)

_LOCK = threading.Lock()
_MODEL: Any = None
_MODEL_NAME: str | None = None

_DEFAULT_MODEL = "cross-encoder/mmarco-mMiniLMv2-L12-H384-v1"


def rerank_enabled() -> bool:
    flag = (os.environ.get("FINRAG_RERANK") or "").strip().lower()
    return flag in ("1", "true", "yes", "on")


def rerank_model_name() -> str:
    return (
        os.environ.get("FINRAG_RERANK_MODEL") or _DEFAULT_MODEL
    ).strip() or _DEFAULT_MODEL


def _get_model():
    global _MODEL, _MODEL_NAME
    name = rerank_model_name()
    with _LOCK:
        if _MODEL is not None and _MODEL_NAME == name:
            return _MODEL
        from sentence_transformers import CrossEncoder

        logger.info("加载 CrossEncoder reranker: %s", name)
        _MODEL = CrossEncoder(name)
        _MODEL_NAME = name
        return _MODEL


class InvalidRerankScores(ValueError):
    """The model did not return one finite score per candidate."""


def _scores(raw, count):
    if isinstance(raw, (str, bytes, bytearray, memoryview, Mapping)):
        raise InvalidRerankScores
    if not isinstance(raw, Sequence):
        from numpy import ndarray

        if not isinstance(raw, ndarray) or raw.ndim != 1 or raw.dtype.kind not in "iuf":
            raise InvalidRerankScores
    try:
        values = list(raw)
        if len(values) != count or any(isinstance(v, bool) or not isinstance(v, Real) for v in values):
            raise InvalidRerankScores
        scores = [float(v) for v in values]
    except (TypeError, ValueError, OverflowError) as exc:
        raise InvalidRerankScores from exc
    if not all(map(math.isfinite, scores)):
        raise InvalidRerankScores
    return scores


def rerank_hits(
    query: str,
    hits: list[dict],
    *,
    top_n: int = 5,
) -> list[dict]:
    """按 (query, text) 交叉编码打分，取 top_n；空列表原样返回。"""
    if not hits or top_n <= 0:
        return []
    q = (query or "").strip()
    if not q:
        return hits[:top_n]

    pairs: list[tuple[str, str]] = []
    for h in hits:
        text = (h.get("text") or "").strip()
        if len(text) > 1500:
            text = text[:1500]
        pairs.append((q, text or " "))

    model = _get_model()
    scores = _scores(model.predict(pairs), len(pairs))
    scored = list(zip(hits, scores, strict=True))
    scored.sort(key=lambda x: x[1], reverse=True)
    out: list[dict] = []
    for hit, score in scored[:top_n]:
        row = dict(hit)
        row["rerank_score"] = score
        out.append(row)
    return out
