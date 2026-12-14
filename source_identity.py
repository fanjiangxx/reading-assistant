"""Resolve scoped chunk identities before expansion, tool use and citation."""

from collections import defaultdict
from hashlib import sha256


def digest(text: str) -> str:
    return sha256(text.encode("utf-8")).hexdigest()


def unique_start(text: str, quote: str) -> int | None:
    start = text.find(quote)
    if not quote or start < 0 or text.find(quote, start + 1) >= 0:
        return None
    return start


def key(hit: dict) -> tuple:
    return hit.get("doc_id"), hit.get("page"), hit.get("id")


def identity(hit: dict) -> tuple:
    version = hit.get("chunk_version") or digest(hit.get("text") or "")
    return (*key(hit), version)


def scoped_hits(hits: list[dict], chunks: list[dict], scopes: list[str] | None) -> list[dict]:
    """Keep search order. A label shared inside this scope cannot authorize a citation."""
    allowed = set(scopes or ())
    selected = {}
    versions = defaultdict(set)
    for hit in hits:
        if not allowed or hit.get("doc_id") in allowed:
            locator = identity(hit)
            selected.setdefault(locator, hit)
            versions[hit.get("id")].add(locator)
    for chunk in chunks:
        if chunk.get("id") in versions and (not allowed or chunk.get("doc_id") in allowed):
            versions[chunk.get("id")].add(identity(chunk))
    return [
        dict(hit, ambiguous=True) if len(versions[hit.get("id")]) > 1 else hit
        for hit in selected.values()
    ]


def passage_hit(chunks: list[dict], chunk_id: str, scopes: list[str],
                prior: list[dict] | None = None) -> dict | None:
    candidates = [h for h in chunks if h.get("id") == chunk_id
                  and (not scopes or h.get("doc_id") in scopes)]
    seen = {identity(h) for h in prior or () if h.get("id") == chunk_id}
    if len(seen) > 1:
        return None
    if seen:
        doc, *_ = next(iter(seen))
        matches = [h for h in candidates if h.get("doc_id") == doc]
    else:
        matches = candidates
    if len(matches) != 1 or (seen and identity(matches[0]) not in seen):
        return None
    hit = matches[0]
    return dict(hit, ambiguous=True) if len(candidates) > 1 else hit
