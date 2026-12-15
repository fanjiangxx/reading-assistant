"""同页扩窗：小块检索定位后，生成前把同一页邻近切块拼进证据。

形状对齐 Parent Document「小块找、大块读」，但不另建父子索引——
直接用现有切块合同（doc_id + page）在同页扩窗。
"""

from __future__ import annotations

import json
import os
from typing import Any

from page_coordinates import Layout, boundaries, chunk_proof, layout, visible
from prompt_windows import bind_window, page_index
from source_identity import digest, identity, key, scoped_hits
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


def _old_window(rows, plan: Layout, idx, lo, hi, limit, *, replay=False, known=False):
    """Recreate only the displayed parts of the old, individually trimmed groups."""
    center = rows[idx]["text"]
    left = "\n".join(c["text"] for c in rows[lo:idx])
    right = "\n".join(c["text"] for c in rows[idx + 1:hi])
    budget = limit - len(center)
    prefix = suffix = ""
    if budget > 0 and idx > lo:
        take = budget // 2 if idx + 1 < hi else budget
        prefix = left[-take:]
        budget -= len(prefix)
    if budget > 0:
        suffix = right[:budget]

    parts = [s.strip() for s in (prefix, center, suffix) if s.strip()]
    full = ("\n".join(parts) if parts else center)[:limit]
    start = plan.offsets[idx]
    if prefix.strip():
        start -= 1 + len(prefix.lstrip())
    else:
        start += len(center) - len(center.lstrip())
    offset = start if start >= 0 and plan.plain and plan.text.startswith(full, start) else None
    if not replay:
        return full, offset, []
    groups = (
        (lo, idx, prefix, len(left) - len(prefix)),
        (idx, idx + 1, center, 0),
        (idx + 1, hi, suffix, 0),
    )
    return full, offset, _old_cuts(rows, groups, full, idx, known)


def _old_cuts(rows, groups, full, idx, known):
    cuts = set(boundaries(full))
    cursor = 0
    for low, high, group, origin in groups:
        if not group.strip():
            continue
        begin = origin + len(group) - len(group.lstrip())
        stop = origin + len(group.rstrip())
        offset = 0
        for i in range(low, high):
            text = rows[i]["text"]
            a, b = max(0, begin - offset), min(len(text), stop - offset)
            offset += len(text) + 1
            if b <= a:
                continue
            if cursor:
                cuts.add(cursor)
                cursor += 1
            if not known and i != idx:
                # Pre-boundary cards only identified the center chunk.
                cuts.update(cursor + n for n, char in enumerate(text[a:b]) if char == "\n")
            cursor += b - a
    return sorted(cut for cut in cuts if cut < len(full))


def _fragment_proof(rows, i, lo, hi):
    members = [(key(c), digest(c["text"])) for c in rows[lo:hi]]
    return digest(json.dumps((i - lo, members), ensure_ascii=False))


class PageWindows:
    """One layout and book lookup per request, shared by all hits and selections."""

    def __init__(self, chunks: list[dict]):
        self.chunks = chunks
        self.books = {}
        self.pages = {}
        self.limit = _max_chars()
        self.neighbors = _neighbor_n()

    def _resolve(self, hit):
        doc, page, cid = key(hit)
        if not doc or type(page) is not int or page <= 0:
            return None
        if (doc, page) not in self.pages:
            rows = _page_chunks(doc, page, self.chunks)
            if not rows:
                return None
            plan = layout(rows, self.books)
            self.pages[doc, page] = rows, plan, page_index(rows, plan)
        rows, plan, index = self.pages[doc, page]
        matches = [i for i, c in enumerate(rows) if c["id"] == cid]
        if len(matches) != 1 or rows[matches[0]]["text"] != hit.get("text"):
            return None
        i = matches[0]
        lo = max(0, i - self.neighbors)
        hi = min(len(rows), i + self.neighbors + 1)
        return rows, plan, index, i, lo, hi

    def _slice(self, rows, plan, i, lo, hi):
        if plan.plain:
            old, offset, _ = _old_window(rows, plan, i, lo, hi, self.limit)
            if offset is not None:
                return offset, offset + len(old), plan.legacy
        start, end = visible(plan, i, lo, hi, self.limit)
        return start, end, False

    def expand(self, hit):
        resolved = self._resolve(hit)
        if not resolved:
            return dict(hit, ambiguous=True)
        rows, plan, index, i, lo, hi = resolved
        start, end, legacy = self._slice(rows, plan, i, lo, hi)
        text = plan.text[start:end]
        out = dict(hit, text=text, expanded=text != hit["text"])
        out.pop("window_proof", None)
        out.pop("window_breaks", None)
        if not legacy:
            out["window_proof"] = plan.signature(start, end, i)
        elif out["expanded"]:
            out["fragment_proof"] = _fragment_proof(rows, i, lo, hi)
        if breaks := plan.cuts_in(start, end):
            out["window_breaks"] = breaks
        out.pop("page_span", None)
        out.pop("page_origin", None)
        return bind_window(hit, out, index, i, "", start=start)

    def verified_breaks(self, source, row, proof, *, group):
        if not proof and source["boundary"] == "chunk":
            if source.get("chunk_proof") and chunk_proof(row) != source["chunk_proof"]:
                return None
            full = row["text"]
            cuts = boundaries(full)
        else:
            resolved = self._resolve(row)
            if not resolved or not page_expand_enabled():
                return None
            rows, plan, _, i, lo, hi = resolved
            if proof:
                left, right, _ = self._slice(rows, plan, i, lo, hi)
                if proof != plan.signature(left, right, i):
                    return None
                full = plan.text[left:right]
                cuts = plan.cuts_in(left, right)
            else:
                stamp = source.get("fragment_proof")
                if stamp and stamp != _fragment_proof(rows, i, lo, hi):
                    return None
                full, offset, cuts = _old_window(rows, plan, i, lo, hi, self.limit, replay=True, known=bool(stamp))
                if group and offset is None and any(source["start"] <= p < source["end"] for p in cuts):
                    return None
        if (digest(full) != source["version"] or source["end"] > len(full)
                or full[source["start"]:source["end"]] != source["text"]):
            return None
        return cuts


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
    resolver = PageWindows(all_chunks)
    return [resolver.expand(h) for h in hits]
