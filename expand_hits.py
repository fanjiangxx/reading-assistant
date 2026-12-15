"""同页扩窗：小块检索定位后，生成前把同一页邻近切块拼进证据。

形状对齐 Parent Document「小块找、大块读」，但不另建父子索引——
直接用现有切块合同（doc_id + page）在同页扩窗。
"""

from __future__ import annotations

import os
from collections import Counter
from typing import Any

from prompt_windows import Page, bind_window, page_index
from source_identity import identity, key, scoped_hits
from store import load_chunks

# 单条命中扩窗后正文上限；多命中合计仍受 generate 列表长度约束
_DEFAULT_MAX_CHARS = 1800
_DEFAULT_NEIGHBORS = 2  # 同页前后各最多拼几块


def page_expand_enabled() -> bool:
    """FINRAG_PAGE_EXPAND 默认开；0/false/off/no 关闭。"""
    raw = (os.environ.get("FINRAG_PAGE_EXPAND") or "1").strip().lower()
    return raw not in ("0", "false", "no", "off")


def _max_chars() -> int:
    raw = (os.environ.get("FINRAG_PAGE_EXPAND_CHARS") or str(_DEFAULT_MAX_CHARS)).strip()
    try:
        n = int(raw)
    except ValueError:
        return _DEFAULT_MAX_CHARS
    return max(400, min(n, 6000))


def _neighbor_n() -> int:
    raw = (os.environ.get("FINRAG_PAGE_EXPAND_NEIGHBORS") or str(_DEFAULT_NEIGHBORS)).strip()
    try:
        n = int(raw)
    except ValueError:
        return _DEFAULT_NEIGHBORS
    return max(0, min(n, 8))


def _page_chunks(doc_id: str, page: int, all_chunks: list[dict]) -> list[dict]:
    """同书同页切块，保持入库顺序。"""
    return [
        c
        for c in all_chunks
        if (c.get("doc_id") or "") == doc_id and int(c.get("page") or -1) == page
    ]


def _expand_one(
    hit: dict, all_chunks: list[dict], *, max_chars: int, neighbors: int,
    pages: dict[tuple[str, int], Page | None], repeated: set,
) -> dict:
    """返回新 hit（id/page/doc_id 不变，text 可能加长）。"""
    doc_id = str(hit.get("doc_id") or "")
    try:
        page = int(hit.get("page"))
    except (TypeError, ValueError):
        return dict(hit)
    cid = str(hit.get("id") or "")
    siblings = _page_chunks(doc_id, page, all_chunks)
    if not siblings:
        return dict(hit)

    centers = [i for i, c in enumerate(siblings) if str(c.get("id") or "") == cid]
    if len(centers) != 1 or siblings[centers[0]].get("text") != hit.get("text"):
        return dict(hit, ambiguous=True)
    idx = centers[0]

    lo = max(0, idx - neighbors)
    hi = min(len(siblings), idx + neighbors + 1)
    window = siblings[lo:hi]
    # 以命中块为中心向两侧拼，优先保留命中全文
    center = str(siblings[idx].get("text") or "")
    parts_left: list[str] = []
    parts_right: list[str] = []
    for c in reversed(window[: idx - lo]):
        parts_left.insert(0, str(c.get("text") or ""))
    for c in window[idx - lo + 1 :]:
        parts_right.append(str(c.get("text") or ""))

    budget = max_chars - len(center)
    left_joined = ""
    right_joined = ""
    if budget > 0 and parts_left:
        left_blob = "\n".join(parts_left)
        take = min(len(left_blob), budget // 2 if parts_right else budget)
        left_joined = left_blob[-take:] if take < len(left_blob) else left_blob
        budget -= len(left_joined)
    if budget > 0 and parts_right:
        right_blob = "\n".join(parts_right)
        right_joined = right_blob[:budget]

    chunks_text = []
    if left_joined.strip():
        chunks_text.append(left_joined.strip())
    if center.strip():
        chunks_text.append(center.strip())
    if right_joined.strip():
        chunks_text.append(right_joined.strip())
    merged = "\n".join(chunks_text) if chunks_text else str(hit.get("text") or "")

    out = dict(hit)
    out["text"] = merged[:max_chars]
    out["expanded"] = merged != str(hit.get("text") or "")
    if (doc_id, page) not in repeated:
        return out
    if (doc_id, page) not in pages:
        pages[doc_id, page] = page_index(siblings)
    return bind_window(hit, out, pages[doc_id, page], idx, left_joined)


_NUMERIC_Q_MARKERS = ("多少", "几", "比例", "金额", "总数", "同比", "增长", "占比", "汇率")


def wants_prev_page(problem: str) -> bool:
    """数值/表格题才补上一页：表格行常跨页，纯语义题补页只会加噪。"""
    text = problem or ""
    return any(m in text for m in _NUMERIC_Q_MARKERS)


def expand_hits_prev_page(hits: list[dict] | None, problem: str, max_extra: int = 4) -> list[dict]:
    """数值题把 hit 的上一页切块追加到证据末尾，救“表头/合计在上一页”的近失。"""
    if not hits or not page_expand_enabled() or not wants_prev_page(problem):
        return list(hits or [])
    all_chunks: list[dict[str, Any]] = list(load_chunks())
    retrieved = {key(h) for h in hits}
    seen = set()
    extras: list[dict] = []
    for hit in hits:
        doc_id = str(hit.get("doc_id") or "")
        try:
            page = int(hit.get("page"))
        except (TypeError, ValueError):
            continue
        for c in _page_chunks(doc_id, page - 1, all_chunks):
            if not c.get("id") or key(c) in retrieved or identity(c) in seen:
                continue
            seen.add(identity(c))
            extras.append(c)
            if len(extras) >= max_extra:
                return list(hits) + extras
    return list(hits) + extras


def expand_hits_same_page(hits: list[dict] | None, *, chunks: list[dict] | None = None) -> list[dict]:
    """只在实际命中的书内检查来源，关闭扩窗时仍标记同号冲突。"""
    if not hits:
        return []
    all_chunks = load_chunks() if chunks is None else chunks
    hits = scoped_hits(hits, all_chunks, [h.get("doc_id") for h in hits])
    if not page_expand_enabled():
        return hits
    max_chars = _max_chars()
    neighbors = _neighbor_n()
    counts = Counter((h.get("doc_id"), h.get("page")) for h in hits)
    repeated = {key for key, count in counts.items() if count > 1}
    pages = {}
    return [
        _expand_one(h, all_chunks, max_chars=max_chars, neighbors=neighbors, pages=pages, repeated=repeated)
        for h in hits
    ]
