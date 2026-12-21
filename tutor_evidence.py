"""Trace only source-bearing tool results that reach the Tutor's model input."""

from threading import Lock
from time import perf_counter

from langchain_core.callbacks import BaseCallbackHandler
from langchain_core.messages import ToolMessage

from answer_evidence import source_window
from dated_retrieval import initial_query
from source_identity import identity, scoped_hits


def search_sources(query: str, k: int, scopes: list[str], retrieve, chunks: list[dict]) -> tuple[list[dict], list[dict]]:
    """Keep the original ranking, reserving space for missing selected books within k."""
    raw = list(retrieve(query, k=k, doc_ids=scopes or None))
    hits = scoped_hits(raw, chunks, scopes)[:k]
    if len(scopes) < 2 or len(scopes) > k:
        return hits, raw

    # At most two scoped lookups. Never evict the only result for another book.
    seen = {h["doc_id"] for h in hits}
    missing = [doc for doc in scopes if doc not in seen]
    for doc in missing[:2]:
        extra = [h for h in retrieve(query, k=1, doc_ids=[doc]) if h.get("doc_id") == doc]
        raw.extend(extra)
        if not extra:
            continue
        if len(hits) == k:
            first = {}
            for i, hit in enumerate(hits):
                first.setdefault(hit["doc_id"], i)
            hits.pop(max(set(range(k)) - set(first.values())))
        hits.append(extra[0])
    return scoped_hits(hits, chunks, scopes) if missing else hits, raw


def excerpt(hit: dict, limit: int) -> str:
    text = (hit.get("text") or "").strip().replace("\n", " ")
    return text[:limit] + ("…" if len(text) > limit else "")


def remember(bucket: list[dict], hits: list[dict]) -> None:
    existing = {identity(h): h for h in bucket}
    for h in hits:
        row = existing.get(identity(h))
        if row is None:
            row = dict(id=h.get("id"), doc_id=h.get("doc_id"), page=h.get("page"), text=h.get("text") or "")
            bucket.append(row)
            existing[identity(h)] = row
        if h.get("ambiguous"):
            row["ambiguous"] = True


class TutorEvidence(BaseCallbackHandler):
    def __init__(self, candidate_hits: list[dict] | None = None, *, searches=None, question=""):
        self._question = question
        self._searches = searches
        self._seen = set()
        self._candidate_hits = candidate_hits
        self._pending = {}
        self._shown = {}
        self._lock = Lock()

    def first_search(self, query):
        with self._lock:
            question, self._question = self._question, ""
        return initial_query(question, query)

    def record(self, bucket: list[dict], hits: list[dict], *, raw: list[dict] | None = None) -> None:
        with self._lock:
            remember(bucket, hits)
            if self._candidate_hits is not None:
                remember(self._candidate_hits, hits if raw is None else raw)

    def search(self, query, k, scopes, retrieve, chunks, bucket):
        """Record only counts in retrieval completion order, never queries or source text."""
        started = perf_counter()
        hits, raw = search_sources(query, k, scopes, retrieve, chunks)
        elapsed = round((perf_counter() - started) * 1000, 1)
        self.record(bucket, hits, raw=raw)
        if self._searches is not None:
            ids = {identity(h) for h in hits}
            with self._lock:
                self._searches.append({
                    "returned": len(ids), "new": len(ids - self._seen),
                    "repeated": len(ids & self._seen), "retrieval_ms": elapsed,
                })
                self._seen.update(ids)
        return hits

    def track(self, name: str, result: str, hits: list[dict], limit: int | None = None,
              *, context_range: tuple[int, int] | None = None) -> str:
        windows = []
        for hit in hits:
            raw = hit.get("text")
            if not raw or not raw.strip():
                continue
            start = len(raw) - len(raw.lstrip()) if limit else 0
            end = start + min(limit, len(raw.strip())) if limit else len(raw)
            source = source_window(hit, origin=name, retrieved=limit is not None,
                                   provided=True, start=start, end=end)
            if limit and "\n" in source["text"]:
                source["provided_text"] = source["text"].replace("\n", " ")
            if context_range:
                source["context_range"] = list(context_range)
            windows.append(source)
        with self._lock:
            self._pending.setdefault((name, result), []).extend(windows)
        return result

    def on_chat_model_start(self, serialized, messages, **kwargs):
        with self._lock:
            for batch in messages:
                for msg in batch:
                    if not isinstance(msg, ToolMessage) or not isinstance(msg.content, str):
                        continue
                    for source in self._pending.get((msg.name, msg.content), []):
                        self._merge(source)

    def _merge(self, source: dict) -> None:
        locator = identity(source)
        old = self._shown.get(locator)
        if not old:
            self._shown[locator] = source
            return
        priority = {"quiz_or_feynman": 0, "search_book": 1, "open_passage": 2}
        window = max((old, source), key=lambda s: priority.get(s["origin"], 0))
        merged = dict(window, retrieved=old["retrieved"] or source["retrieved"])
        if old.get("ambiguous") or source.get("ambiguous"):
            merged["ambiguous"] = True
        self._shown[locator] = merged

    def windows(self) -> list[dict]:
        with self._lock:
            return list(self._shown.values())
