"""A request owns its publisher binding, document versions and retrieval rows."""

from contextvars import ContextVar
from threading import Event
from types import MappingProxyType

from fastapi import Request

from job_state import Pending

_current = ContextVar("publication_corpus", default=None)


binding = _current.get


def current():
    corpus = binding()
    return corpus if corpus and corpus.names else None


async def request_corpus(request: Request):
    token = _current.set(Corpus(request))
    try:
        yield
    finally:
        _current.reset(token)


class Expired(Pending):
    """Evidence lost its authorization before the next handoff."""


class Corpus:
    def __init__(self, request):
        self.request = request
        self.names = MappingProxyType({})
        self._subject = None
        self._expired = Event()
        self.cancelled = Event()
        self.revision = None
        self._rows = None
        self.selection = None

    def _get(self, name, part, version=None, **options):
        from published_book import Selection, checked
        from routers.library import _catalog

        port, uid = _catalog(self.request)
        if self._subject is None:
            self._subject = uid
        if uid != self._subject or self._expired.is_set():
            raise Expired
        choice = Selection(doc_id=name, part=part, version=version, **options)
        obj = checked(choice, port.books(uid, reading=choice))
        if "absent" in obj or obj["data"] is None:
            raise Pending
        data = obj["data"]
        if "revision" in data:
            if self.revision is None:
                self.revision = data["revision"]
            if self.revision != data["revision"]:
                raise Pending
        return obj["version"], data

    def open(self, names, required=None, target=None):
        if self._rows is not None:
            if not set(names) <= self.names.keys() or required is not None:
                raise Pending
            return
        if not names:
            from routers.library import _catalog

            port, uid = _catalog(self.request)
            required = {row["name"]: row["version"] for row in port.books(uid, versions=True)["books"]}
            names = required.keys()
        if not names:
            raise Pending
        rows = []
        versions = {}
        for name in dict.fromkeys(names):
            expected = target if name == self.request.query_params.get("doc_id", "").strip() else None
            if required is not None:
                if not isinstance(required, dict) or not required.get(name):
                    raise Pending
                expected = required[name]
            version, data = self._get(name, "inventory", expected)
            versions[name] = version
            rows.extend(data["rows"])
        self._rows, self.names = rows, MappingProxyType(versions)

    def select(self, names, versions):
        if self._rows is not None or self.selection is not None:
            raise Pending
        self.selection = names, versions

    def rows(self):
        if self._rows is None and self.selection:
            self.open(*self.selection)
        if self._rows is None:
            from publication_intent import target_version

            route = self.request.scope["path"]
            if route not in ("/ask", "/tutor"):
                raise Pending
            params = self.request.query_params
            names = [params.get("doc_id", ""), *params.get("doc_ids", "").split(",")]
            target = target_version(self.request)
            if target and not names[0].strip():
                raise Pending
            self.open([n.strip() for n in names if n.strip()], target=target)
        return self._rows

    def verify(self):
        self._confirm("stamp")

    def _confirm(self, part):
        if self._expired.is_set():
            raise Expired
        try:
            for name, version in self.names.items():
                self._get(name, part, version)
        except Exception as exc:
            self._expired.set()
            raise Expired from exc
        if self._expired.is_set():
            raise Expired

    def prove(self):
        self._confirm("proof")

    def authorize(self, *, continuation=False):
        self._confirm("stamp" if continuation else "proof")
        disconnected = getattr(self.request.state, "stream_disconnected", None)
        if self.cancelled.is_set() or (disconnected and disconnected.is_set()):
            raise Expired

    def scope(self, doc_ids, doc_id):
        names = doc_ids or ([doc_id] if doc_id else self.names)
        if not names or not set(names) <= self.names.keys():
            raise Pending
        return dict.fromkeys(names)

    def dense(self, query, k, doc_ids, doc_id, limit):
        hits = []
        for name in self.scope(doc_ids, doc_id):
            _, data = self._get(name, "matches", self.names[name], question=query, count=k)
            hits.extend(h for h in data["rows"] if h["distance"] <= limit)
        return sorted(hits, key=lambda h: h["distance"])[:k]

    def read(self, name, part, **options):
        if name not in self.names:
            raise Pending
        _, data = self._get(name, part, self.names[name], **options)
        return dict(ok=True, doc_id=name, **data)
