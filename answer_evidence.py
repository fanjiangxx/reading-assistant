"""Per-turn evidence. Offsets are Unicode [start, end) in a chunk or its page window."""

from __future__ import annotations

import re
from collections import Counter
from hashlib import sha256
from uuid import uuid4

from cite_check import CITE_RE, find_cite_hit

MAX_EXCERPT = 6000
_BREAK = re.compile(
    r"(?:[。！？；!?;]+|\.(?=\s|$))[ \t]*(?:(?:[、，,][ \t]*)?" + CITE_RE.pattern
    + r"[ \t]*)*|(?<=\])[，,](?![ \t]*\[)|\n+"
)
_PHRASE = re.compile(r"""[，,。！？；;：:、\n“”'"《》]+""")


def digest(text: str) -> str:
    return sha256(text.encode("utf-8")).hexdigest()


def unique_start(text: str, quote: str) -> int | None:
    start = text.find(quote)
    if not quote or start < 0 or text.find(quote, start + 1) >= 0:
        return None
    return start


def key(hit: dict) -> tuple:
    return hit.get("doc_id"), hit.get("page"), hit.get("id")


def source_window(
    hit: dict, *, origin: str, retrieved: bool, provided: bool | None,
    start: int = 0, end: int | None = None, raw: dict | None = None,
) -> dict:
    text = hit["text"]
    doc, page, cid = key(hit)
    end = min(len(text) if end is None else end, start + MAX_EXCERPT)
    result = {
        "id": cid, "chunk_id": cid, "doc_id": doc, "title": hit.get("title") or doc, "page": page,
        "text": text[start:end], "start": start, "end": end, "clipped": start > 0 or end < len(text),
        "origin": origin, "retrieved": retrieved, "provided": provided, "cited": False,
        "boundary": "page_window" if raw and raw["text"] != text else "chunk",
        "version": digest(text), "chunk_version": digest((raw or hit)["text"]),
    }
    if result["boundary"] == "page_window":
        result["retrieved_text"] = raw["text"][:MAX_EXCERPT]
    return result


def ask_windows(hits: list[dict], meta: dict) -> list[dict]:
    if "retrieved" not in meta:
        return []  # Calculated table summaries and legacy producers are not verbatim chunks.
    candidates = {key(hit): hit for hit in meta["retrieved"]}
    windows = []
    for hit in hits:
        if not hit.get("text"):
            continue
        raw = candidates.get(key(hit))
        windows.append(source_window(
            hit, origin="search" if raw else "previous_page", raw=raw,
            retrieved=raw is not None, provided=True,
        ))
    return windows


def _ref(label: str, source: dict, prose: str) -> dict:
    ref = {"source_id": source["id"], "label": label, "support": None}
    phrases = sorted((s.strip() for s in _PHRASE.split(prose)), key=len, reverse=True)
    for quote in phrases:
        if 4 <= len(quote) <= 180 and (start := unique_start(source["text"], quote)) is not None:
            ref.update(quote=quote, start=start, end=start + len(quote), alignment="posthoc_exact")
            break
    return ref


def _claims(answer: str, sources: list[dict]) -> list[dict]:
    claims = []
    cursor = 0
    for end in [*(m.end() for m in _BREAK.finditer(answer)), len(answer)]:
        block = answer[cursor:end]
        start = cursor + len(block) - len(block.lstrip())
        cursor = end
        text = block.strip()
        if not text:
            continue
        refs, unknown = [], []
        prose = CITE_RE.sub(" ", text)
        for label in CITE_RE.finditer(text):
            source, _ = find_cite_hit(label[1].strip(), sources)
            if not source or str(source["page"]) != label[2]:
                unknown.append(label[0])
                continue
            source["cited"] = True
            if not any(ref["source_id"] == source["id"] for ref in refs):
                refs.append(_ref(label[0], source, prose))
        claims.append(dict(id=f"c{len(claims) + 1}", text=text, start=start, end=start + len(text),
                           refs=refs, unresolved=unknown))
    return claims


def build_evidence(lease, windows: list[dict], *, parent: dict | None = None) -> dict | None:
    pool = {}
    for source in windows:
        doc, page, cid = key(source)
        if not (doc and page and cid and source["text"].strip()):
            continue
        if lease.scopes and doc not in lease.scopes:
            continue
        identity = key(source)
        if identity in pool and pool[identity] != source:
            pool[identity] = None
        else:
            pool[identity] = source
    sources = [s for s in pool.values() if s]
    if not sources:
        return None
    answer = lease.answer.strip()
    claims = _claims(answer, sources)
    labels = Counter(s["id"] for s in sources)
    for source in sources:
        if labels[source["id"]] > 1:
            source["id"] = uuid4().hex
    return {
        "version": 1, "turn_id": uuid4().hex, "answer_version": digest(answer),
        "doc_id": lease.scope, "scope": lease.scopes, "sources": sources,
        "claims": claims, **(parent or {}),
    }
