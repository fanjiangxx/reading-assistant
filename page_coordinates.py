"""Coordinates are local Unicode offsets into one version of a reading unit."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path

from source_identity import digest, unique_start

_SUPPLEMENTS = re.compile(r"\n(?=【(?:图表说明|表格|表格结构|图表)】)")
_BOUNDARY = "\n\n"


def _seal(chunk: dict, version: str, start: int, end: int, gap: str = "") -> str:
    binding = (chunk["doc_id"], chunk["page"], chunk["id"], version, start, end, gap, chunk["text"])
    return digest(json.dumps(binding, ensure_ascii=False))


def record(chunk: dict, version: str, start: int, end: int, gap: str = "") -> dict:
    return dict(start=start, end=end, version=version, gap=gap, seal=_seal(chunk, version, start, end, gap))


def fragment_record(chunk: dict, version: str, ordinal: int) -> dict:
    return dict(version=version, ordinal=ordinal, seal=_seal(chunk, version, ordinal, -1))


def checked_origin(chunk: dict) -> dict | None:
    origin = chunk.get("page_origin")
    if not isinstance(origin, dict):
        return None
    ordinal, version = origin.get("ordinal"), origin.get("version")
    if type(ordinal) is not int or ordinal < 0 or not isinstance(version, str) or len(version) != 64:
        return None
    return origin if fragment_record(chunk, version, ordinal) == origin else None


def chunk_proof(chunk: dict) -> str | None:
    if checked_position(chunk):
        return chunk["page_span"]["seal"]
    if origin := checked_origin(chunk):
        return origin["seal"]
    return None


@dataclass(frozen=True)
class Position:
    version: str
    start: int
    end: int
    gap: str = ""


def checked_position(chunk: dict) -> Position | None:
    span = chunk.get("page_span")
    if not isinstance(span, dict):
        return None
    start, end, version = span.get("start"), span.get("end"), span.get("version")
    if type(start) is not int or type(end) is not int or not isinstance(version, str):
        return None
    if start < 0 or end - start != len(chunk["text"]) or len(version) != 64:
        return None
    gap = span.get("gap", "")
    if not isinstance(gap, str) or (gap and not gap.isspace()):
        return None
    if span.get("seal") != _seal(chunk, version, start, end, gap):
        return None
    return Position(version, start, end, gap)


def _units(doc_id: str) -> dict[int, str]:
    # Opening a scanned PDF or an Office preview could start another extraction.
    if Path(doc_id).suffix.lower() in {".pdf", ".docx", ".pptx"}:
        return {}
    import book_view

    try:
        units = book_view._load_units(doc_id)
    except (OSError, ValueError, RuntimeError, KeyError):
        return {}
    unique = {}
    for page, text in units:
        unique[page] = text if page not in unique else ""
    return unique


def _positions(chunks: list[dict], books: dict) -> tuple[list[Position | None], str]:
    doc, page = chunks[0]["doc_id"], chunks[0]["page"]
    if any("page_span" in c or "page_origin" in c for c in chunks) or len(chunks) == 1 or not doc:
        return [checked_position(c) for c in chunks], ""
    if doc not in books:
        books[doc] = _units(doc)
    raw = books[doc].get(page, "")
    if not raw:
        return [None] * len(chunks), ""
    version = digest(raw)
    positions = []
    for chunk in chunks:
        text = chunk["text"]
        start = unique_start(raw, text)
        positions.append(None if start is None else Position(version, start, start + len(text)))
    return positions, raw


def boundaries(text: str) -> list[int]:
    return [match.start() for match in _SUPPLEMENTS.finditer(text)]


def continuous(cuts, start: int, end: int) -> bool:
    return not any(start <= cut < end for cut in cuts)


@dataclass
class Layout:
    text: str
    offsets: list[int]
    ends: list[int]
    cuts: list[int]
    positions: list[Position | None]
    fragments: list[str | None]
    plain: bool
    legacy: bool

    def signature(self, start: int, end: int, index: int) -> str:
        anchors = [
            (p.version, p.start, p.end, offset - start) if p else (stamp, offset - start, stop - start)
            for p, stamp, offset, stop in zip(self.positions, self.fragments, self.offsets, self.ends, strict=True)
            if start < stop and offset < end
        ]
        return digest(json.dumps([anchors, start - self.offsets[index], self.cuts_in(start, end)]))

    def cuts_in(self, start: int, end: int):
        return [pos - start for pos in self.cuts if start <= pos < end]


def _join(prev, cur, left, right, raw):
    if not prev or not cur or prev.version != cur.version or cur.start <= prev.start or cur.end < prev.end:
        return None
    if prev.end < cur.start:
        gap = raw[prev.end:cur.start] if raw else cur.gap
        if prev.end + len(gap) != cur.start:
            return None
        return (gap, 0) if gap and gap.isspace() else None
    overlap = prev.end - cur.start
    if overlap and left[-overlap:] != right[:overlap]:
        return None
    return "", overlap


def layout(chunks: list[dict], books: dict) -> Layout:
    positions, raw = _positions(chunks, books)
    legacy = (not any("page_span" in c or "page_origin" in c for c in chunks)
              and chunks[0]["page"] not in books.get(chunks[0]["doc_id"], {}))
    page_version = digest(raw) if raw else ""
    fragments = [
        None if point else chunk_proof(c) or _seal(c, page_version, i, -1)
        for i, (point, c) in enumerate(zip(positions, chunks, strict=True))
    ]
    parts, offsets, ends, cuts = [], [], [], []
    cursor, plain = 0, True
    for i, (chunk, point) in enumerate(zip(chunks, positions, strict=True)):
        text = chunk["text"]
        gap, skip = "", 0
        if i:
            link = _join(positions[i - 1], point, chunks[i - 1]["text"], text, raw)
            if link is None:
                gap = "\n" if legacy or "page_origin" in chunk else _BOUNDARY
                cuts.extend(range(cursor, cursor + len(gap)))
            else:
                gap, skip = link
            plain = plain and gap == "\n" and not skip
        offsets.append(cursor + len(gap) - skip)
        parts.extend((gap, text[skip:]))
        cursor += len(gap) + len(text) - skip
        ends.append(cursor)
    body = "".join(parts)
    cuts.extend(boundaries(body))
    return Layout(body, offsets, ends, sorted(set(cuts)), positions, fragments, plain, legacy)


def visible(plan: Layout, index: int, lo: int, hi: int, limit: int) -> tuple[int, int]:
    left, right = plan.offsets[lo], plan.ends[hi - 1]
    anchor, end = plan.offsets[index], plan.ends[index]
    budget = max(0, limit - (end - anchor))
    before = min(anchor - left, budget // 2 if right > end else budget)
    start = max(left, anchor - max(before, budget - (right - end)))
    return start, min(start + limit, right)
