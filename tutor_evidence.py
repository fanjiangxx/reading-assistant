"""Trace only source-bearing tool results that reach the Tutor's model input."""

from threading import Lock

from langchain_core.callbacks import BaseCallbackHandler
from langchain_core.messages import ToolMessage

from answer_evidence import key, source_window


def excerpt(hit: dict, limit: int) -> str:
    text = (hit.get("text") or "").strip().replace("\n", " ")
    return text[:limit] + ("…" if len(text) > limit else "")


def remember(bucket: list[dict], hits: list[dict]) -> None:
    for h in hits:
        if not any(key(x) == key(h) for x in bucket):
            bucket.append(dict(id=h.get("id"), doc_id=h.get("doc_id"), page=h.get("page"), text=h.get("text") or ""))


class TutorEvidence(BaseCallbackHandler):
    def __init__(self):
        self._pending = {}
        self._shown = {}
        self._lock = Lock()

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
            self._pending[name, result] = windows
        return result

    def on_chat_model_start(self, serialized, messages, **kwargs):
        with self._lock:
            for batch in messages:
                for msg in batch:
                    if not isinstance(msg, ToolMessage) or not isinstance(msg.content, str):
                        continue
                    for source in self._pending.get((msg.name, msg.content), []):
                        old = self._shown.get(key(source))
                        if not old:
                            self._shown[key(source)] = source
                            continue
                        window = max((old, source), key=lambda w: len(w["text"]))
                        self._shown[key(source)] = dict(window, retrieved=old["retrieved"] or source["retrieved"])

    def windows(self) -> list[dict]:
        return list(self._shown.values())
