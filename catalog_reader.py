"""Request-scoped projection for application adapters. No caller-supplied generation."""

import json
import math
import time
from dataclasses import dataclass

import doc_catalog as ledger
from job_state import Pending


@dataclass(frozen=True, slots=True)
class Document:
    source: bytes
    chunks: tuple[dict, ...]
    bm25: bytes
    preview: bytes | None
    ocr: tuple[tuple[int, str], ...] = ()
    captions: tuple[tuple[int, str], ...] = ()


def _texts(assets, key):
    if key not in assets:
        return ()
    pages = json.loads(assets[key])["pages"]
    return tuple((int(k), text) for k, text in pages.items() if isinstance(text, str) and text.strip())


class Reader:
    __slots__ = ("_authorize", "_job", "_snapshot", "revision")

    def __init__(self, view, subject, allowed, current, expires_at, job_access):
        if not subject or not math.isfinite(expires_at):
            raise PermissionError
        initial = frozenset(allowed)

        def authorized():
            if time.time() >= expires_at:
                raise PermissionError
            return initial.intersection(current(subject))

        initial = authorized()
        snapshot = view(initial)
        self.revision = snapshot.revision

        def status(job_id):
            if not job_access or not job_access(subject, job_id):
                raise PermissionError
            known = authorized()
            job = ledger.lookup(job_id, for_status=True)
            if not job:
                return None
            name = job.request.doc_id
            if name not in known:
                raise PermissionError
            availability = "unpublished"
            if job.status == "ready":
                availability = _availability(view, job)
            if name not in authorized() or not job_access(subject, job_id):
                raise PermissionError
            return dict(job_id=job_id, status=job.status, availability=availability)

        def access(operation, *args):
            if operation == "names":
                permitted = authorized()
                return tuple(r.request.doc_id for r in snapshot.books if r.request.doc_id in permitted)
            if operation == "read":
                name, = args
                if name not in authorized():
                    raise PermissionError
                item = snapshot.read(name)
                assets = item.derivatives
                return Document(item.source, tuple(item.chunks), assets["bm25"], assets.get("preview"),
                                _texts(assets, "ocr"), _texts(assets, "captions"))
            if operation == "search":
                query, count, scope = args
                return snapshot.search(query, count, scope & authorized())
            raise PermissionError

        self._snapshot = access
        self._job = status
        self._authorize = authorized

    @property
    def documents(self):
        return self._snapshot("names")

    def read(self, name):
        result = self._snapshot("read", name)
        if name not in self._authorize():
            raise PermissionError
        return result

    def search(self, query, k, scopes):
        selected = frozenset(scopes).intersection(self.documents)
        if not selected or k <= 0:
            return []
        hits = self._snapshot("search", query, k, selected)
        if not selected.issubset(self._authorize()):
            raise PermissionError
        return hits

    def status(self, job_id):
        try:
            return self._job(job_id)
        except (PermissionError, Pending):
            raise
        except Exception:
            raise Pending from None


def _availability(view, job):
    name = job.request.doc_id
    latest = view({name})
    if not latest.books:
        return "deleted"
    head, = latest.books
    if head != job.receipt():
        return "superseded"
    latest.read(name)
    if view({name}).books != latest.books:
        raise Pending
    return "available"
