"""Per-turn evidence. Offsets are Unicode [start, end) in a chunk or its page window."""

from __future__ import annotations

import re
from collections import Counter
from uuid import uuid4

from active_corpus import current as current_corpus
from cite_check import CITE_RE, find_cite_hit
from evidence_spans import claim_spans
from page_coordinates import boundaries, chunk_proof, continuous
from source_identity import digest, identity, key, unique_start

MAX_EXCERPT = 6000
_PHRASE = re.compile(r"""[，。！？；;：:、\n“”'"《》「」『』]+|(?<!\d),|,(?!\d)""")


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
    cuts = hit.get("window_breaks") or boundaries(text)
    result["window_breaks"] = [cut - start for cut in cuts if start <= cut < end]
    if stamp := hit.get("fragment_proof"):
        result["fragment_proof"] = stamp
    if result["boundary"] == "chunk" and (proof := chunk_proof(hit)):
        result["chunk_proof"] = proof
    if hit.get("ambiguous"):
        result["ambiguous"] = True
    if result["boundary"] == "page_window":
        result["retrieved_text"] = raw["text"][:MAX_EXCERPT]
    return result


def ask_windows(hits: list[dict], meta: dict) -> list[dict]:
    if "retrieved" not in meta:
        return []  # Calculated table summaries and legacy producers are not verbatim chunks.
    candidates = {}
    for row in meta["retrieved"]:
        candidates.setdefault(key(row), {})[row["text"]] = row
    windows = []
    for hit in hits:
        if not hit.get("text"):
            continue
        versions = candidates.get(key(hit), {})
        raw = next(iter(versions.values())) if len(versions) == 1 else versions.get(hit["text"])
        windows.append(source_window(
            hit, origin="search" if raw else "previous_page", raw=raw,
            retrieved=raw is not None, provided=True,
        ))
        if hit.get("fragment_proof"):
            # Legacy hit rows stay unchanged. Only evidence_v1 owns the fragment map.
            hit.pop("fragment_proof")
            hit.pop("window_breaks", None)
    return windows


def _ref(label: str, source: dict, prose: str, text: str) -> dict:
    ref = {"source_id": source["id"], "label": label, "support": None}
    phrases = sorted((s.strip() for s in _PHRASE.split(prose)), key=len, reverse=True)
    for quote in phrases:
        # A bold or italic wrapper belongs to the answer, not to the source.
        if quote not in source["text"] and (emphasis := re.fullmatch(r"(\*{1,3})([^*]+)\1", quote)):
            quote = emphasis[2].strip()
        if 4 <= len(quote) <= 180 and quote in text and (start := unique_start(source["text"], quote)) is not None:
            if not continuous(source.get("window_breaks", ()), start, start + len(quote)):
                continue
            ref.update(quote=quote, start=start, end=start + len(quote), alignment="posthoc_exact")
            break
    return ref


def _claims(answer: str, sources: list[dict]) -> list[dict]:
    claims = []
    for span in claim_spans(answer):
        refs, unknown = [], []
        for label in CITE_RE.finditer(span.visible):
            if label[0] != span.text[label.start():label.end()]:
                continue
            source, _ = find_cite_hit(label[1].strip(), sources)
            if not source or str(source["page"]) != label[2]:
                unknown.append(label[0])
                continue
            source["cited"] = True
            if not any(ref["source_id"] == source["id"] for ref in refs):
                refs.append(_ref(label[0], source, span.prose(label.start()), span.text))
        claims.append(dict(id=f"c{len(claims) + 1}", text=span.text, start=span.start,
                           end=span.start + len(span.text), refs=refs, unresolved=unknown))
    return claims


def build_evidence(lease, windows: list[dict], *, parent: dict | None = None) -> dict | None:
    pool = {}
    for source in windows:
        doc, page, cid = key(source)
        if not (doc and page and cid and source["text"].strip()):
            continue
        if lease.scopes and doc not in lease.scopes:
            continue
        pool.setdefault(identity(source), source)
    sources = list(pool.values())
    if not sources:
        return None
    answer = lease.answer.strip()
    claims = _claims(answer, sources)
    labels = Counter(s["id"] for s in sources)
    for source in sources:
        if labels[source["id"]] > 1 or source.get("ambiguous"):
            source["id"] = uuid4().hex
    versions = {}
    if corpus := current_corpus():
        versions["publication_versions"] = {s["doc_id"]: corpus.names[s["doc_id"]] for s in sources}
    return {
        **versions,
        "version": 1, "turn_id": uuid4().hex, "answer_version": digest(answer),
        "doc_id": lease.scope, "scope": lease.scopes, "sources": sources,
        "claims": claims, **(parent or {}),
    }
