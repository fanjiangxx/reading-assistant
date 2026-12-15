"""Request-local coordinates in the ordered, newline-joined page chunks."""

from __future__ import annotations

import json
from bisect import bisect_right
from collections import Counter, defaultdict
from dataclasses import dataclass, field

from source_identity import digest

_CHUNK = {"id", "doc_id", "page", "text", "kind", "chunk_version"}
_HIT = _CHUNK | {"distance", "bm25_score", "rrf_score", "rerank_score", "score"}


def _known(row: dict, fields: set[str]) -> bool:
    if row.keys() - fields:
        return False
    for key in ("id", "doc_id", "text"):
        if not isinstance(row.get(key), str) or not row[key].strip():
            return False
    if type(row.get("page")) is not int or row["page"] <= 0:
        return False
    if any(c in row["id"] for c in "[]\r\n"):
        return False
    return "chunk_version" not in row or row["chunk_version"] == digest(row["text"])


@dataclass(frozen=True, slots=True, eq=False)
class Page:
    chunks: tuple[str, ...]
    offsets: tuple[int, ...]
    version: object = field(default_factory=object)

    def covers(self, start: int, text: str) -> bool:
        if start < 0 or not text:
            return False
        first = bisect_right(self.offsets, start) - 1
        last = bisect_right(self.offsets, start + len(text) - 1)
        region = "\n".join(self.chunks[first:last])
        return region.startswith(text, start - self.offsets[first])


def page_index(chunks: list[dict]) -> Page | None:
    if not all(_known(c, _CHUNK) for c in chunks):
        return None
    if len({c["id"] for c in chunks}) != len(chunks):
        return None
    offsets, cursor = [], 0
    for c in chunks:
        offsets.append(cursor)
        cursor += len(c["text"]) + 1
    return Page(tuple(c["text"] for c in chunks), tuple(offsets))


class WindowHit(dict):
    """Only normal hit fields cross a JSON boundary."""

    __slots__ = ("source", "start", "original")


def bind_window(hit: dict, expanded: dict, page: Page | None, index: int, left: str) -> dict:
    if page is None or not _known(hit, _HIT):
        return expanded
    start = page.offsets[index]
    if left.strip():
        start -= 1 + len(left.lstrip())
    else:
        start += len(hit["text"]) - len(hit["text"].lstrip())
    text = expanded["text"]
    if not page.covers(start, text):
        return expanded
    bound = WindowHit(expanded)
    bound.source, bound.start, bound.original = page.version, start, expanded
    return bound


def _carriers(windows: list[tuple[int, int, int]]):
    """Keep one original window per maximal interval, including ties."""
    maximal = []
    for window in sorted(windows, key=lambda w: (w[0], -w[1])):
        if not maximal or window[1] > maximal[-1][1]:
            maximal.append(window)

    groups = defaultdict(list)
    for start, end, i in windows:
        owners = [w for w in maximal if w[0] <= start and end <= w[1]]
        if len(owners) == 1:
            groups[owners[0]].append((i, start, end))
    return groups


def _groups(hits, labels):
    by_page = defaultdict(list)
    counts = Counter(labels)
    for i, hit in enumerate(hits):
        if isinstance(hit, WindowHit) and hit == hit.original and counts[labels[i]] == 1:
            by_page[hit.source].append((hit.start, hit.start + len(hit["text"]), i))
    for windows in by_page.values():
        for (left, _, owner), group in _carriers(windows).items():
            if len(group) < 2:
                continue
            body = hits[owner]["text"]
            if all(body[start - left:end - left] == hits[i]["text"] for i, start, end in group):
                yield group, left, body


def _smaller(packed: list[str], original: list[str]) -> bool:
    after, before = "\n".join(packed), "\n".join(original)
    if len(after) >= len(before):
        return False
    return len(json.dumps(after, ensure_ascii=False).encode()) < len(json.dumps(before, ensure_ascii=False).encode())


def evidence_lines(hits: list[dict], labels: list[str]) -> list[str]:
    lines = [f"{label} {hit['text']}" for label, hit in zip(labels, hits, strict=True)]
    if any("共享正文" in line for line in lines):
        return lines
    for group, left, body in _groups(hits, labels):
        name = group[0][0] + 1
        packed = [
            f"{labels[i]} 共享正文{name}【{start - left}:{end - left}】"
            for i, start, end in group
        ]
        packed[0] += f"（下行起共{len(body)}字符，各标签仅限所标区间，从0起，不含右端）\n{body}"
        original = [lines[i] for i, _, _ in group]
        if not _smaller(packed, original):
            continue
        for (i, _, _), text in zip(group, packed, strict=True):
            lines[i] = text
    return lines
