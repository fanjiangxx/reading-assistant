"""Explicit service for a versioned library. No implicit legacy directory or vector client."""

import json
from copy import deepcopy
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import doc_catalog as ledger
import job_queue
from catalog_objects import PrivateObjects
from catalog_vectors import GenerationIndex
from catalog_versions import Assets, Request, binding, canonical, verify_published
from job_state import Pending, digest


def _read(objects, index, version, *, published=False):
    chunks, derivatives, parser = objects.read_parts(version)
    # Published reads verify this exact byte string against both request and manifest below.
    body = objects._source_bytes(version) if published else objects.source(version)
    return Assets(body, chunks, index.get(version.generation),
                  derivatives, parser, index.signature)


def _verified(objects, index, entry):
    try:
        observed = _read(objects, index, entry, published=True)
        verify_published(entry, observed)
        return observed
    except Exception:
        raise Pending from None


def _check_hits(hits, chunks):
    for hit in hits:
        source = chunks.get(hit["doc_id"], {}).get(hit["id"])
        if not source or hit["page"] != source["page"] or hit["text"] != source["text"]:
            raise Pending


class LibraryView:
    """Publisher-side audit snapshot. Use Publications.reader for application reads."""

    def __init__(self, open_readback, snapshot, allowed):
        self.revision = snapshot.revision
        self.books = tuple(entry for entry in snapshot.live if entry.request.doc_id in allowed)
        entries = {r.request.doc_id: r for r in self.books}

        def verified(name, media=None):
            if name not in entries:
                raise PermissionError
            return _verified(*(media or open_readback()), entries[name])

        def query(text, count, scopes):
            selected = {r.generation: name for name, r in entries.items() if name in scopes}
            if not selected or count <= 0:
                return []
            objects, index = open_readback()
            for name in selected.values():
                if json.loads(entries[name].manifest)["embedding"] != index.signature:
                    raise Pending
            hits = index.query(index.embeddings.embed_query(text), count, selected)
            chunks = {name: {c["id"]: c for c in verified(name, (objects, index)).chunks}
                      for name in selected.values()}
            _check_hits(hits, chunks)
            for hit in hits:
                hit.pop("physical")
            return hits

        self._verified = verified
        self._query = query

    def read(self, doc_id: str) -> Assets:
        if not isinstance(doc_id, str):
            raise PermissionError
        return self._verified(doc_id)

    def search(self, query: str, k: int, scopes: set[str]) -> list[dict]:
        try:
            return self._query(query, k, frozenset(scopes))
        except Exception:
            raise Pending from None


class Publications:
    def __init__(self, root: Path, index: GenerationIndex, parser: str, *, workspace=None,
                 cold_reader=None, legacy_manifests=()):
        if not parser.strip():
            raise ValueError("缺少解析版本")
        self.objects = PrivateObjects(root)
        self.index = index
        self.parser = parser
        self.workspace = workspace
        self._cold_reader = cold_reader
        self.legacy_manifests = frozenset(legacy_manifests)

    def _open_readback(self):
        try:
            if self._cold_reader is None:
                return PrivateObjects(self.objects.root), self.index.reopen()
            objects, index = self._cold_reader()
            if index.signature != self.index.signature:
                raise Pending
            return objects, index
        except Exception:
            raise Pending from None

    def view(self, allowed: set[str]) -> LibraryView:
        return LibraryView(self._open_readback, ledger.snapshot(), frozenset(allowed))

    def reader(self, subject, allowed, *, current, expires_at, job_access=None):
        from catalog_reader import Reader

        return Reader(self.view, subject, allowed, current, expires_at, job_access)

    def submit(self, job_id: str, name: str, data: bytes) -> Request:
        prior = ledger.lookup(job_id, internal=True)
        if prior:
            req = Request(job_id, name, prior.request.base, digest(data))
            if prior.request != req:
                raise ledger.Conflict
            return req
        req = self._put_request(job_id, name, data)
        self._stage(req, data)
        ledger.register(req)
        return req

    @staticmethod
    def _put_request(job_id, name, data):
        base = next((r.generation for r in ledger.snapshot().entries if r.request.doc_id == name), None)
        return Request(job_id, name, base, digest(data))

    def _stage(self, req, data):
        try:
            self.objects.store_input(req, data)
        except ValueError:
            raise ledger.Conflict from None
        except OSError:
            raise Pending from None

    def staged_input(self, job_id):
        return self.objects._input(SimpleNamespace(job_id=job_id)).exists()

    def admit(self, uid, job, name, operation, data, *, preflight, authorize, check_target=None):
        """Bind a fresh HTTP command once. A replay never takes a new baseline."""
        prior = ledger.actor_request(uid, job)
        if prior:
            if prior.doc_id != name or prior.operation != operation:
                raise ledger.Conflict
            if operation == "put" and prior.input_sha != digest(data):
                raise ledger.Conflict
            if authorize() is not True:
                raise PermissionError
            if check_target:
                check_target(prior)
            return prior, False

        # An orphaned input cannot grant a fresh admission after an uncertain transaction.
        if self.staged_input(job):
            raise Pending
        if operation == "put":
            req = staged = self._put_request(job, name, data)
        elif operation == "delete":
            current = self._current(name)
            req = Request(job, name, current.generation, current.request.input_sha, operation)
            data = canonical([uid, job, operation, name, req.base, req.input_sha]).encode()
            staged = Request(job, name, req.base, digest(data), operation)
        else:
            raise ledger.Conflict
        if check_target:
            check_target(req)
        preflight()
        if authorize() is not True:
            raise PermissionError
        self._stage(staged, data)
        return req, ledger.register_actor(uid, req, authorize)

    def _build(self, candidate):
        from publication_draft import prepare

        parser = self.parser
        body = self.objects.input(candidate.request)
        draft = self.objects.working_copy(candidate, body, self.workspace)
        chunks, artifacts = prepare(self, candidate, draft, body)
        if parser != self.parser or self.objects.input(candidate.request) != body:
            raise Pending
        vectors = self.index.add(candidate, deepcopy(chunks))
        self.objects.install(candidate, body, draft, deepcopy(chunks), artifacts.copy(), parser)
        logical = {c["id"] for c in chunks}
        if {m.get("logical_id") for m in vectors["metadatas"]} != logical:
            raise Pending
        expected = Assets(body, chunks, vectors, artifacts, parser, self.index.signature, canonical(binding(candidate)))
        observed = _read(self.objects, self.index, candidate)
        hits = self.index.query(vectors["embeddings"][0], 1, {candidate.generation: candidate.request.doc_id})
        ledger.seal(candidate, expected, observed, [hit["physical"] for hit in hits])
        self._check_sealed(candidate)

    def _check_sealed(self, candidate):
        row = ledger.lookup(candidate.request.job_id, for_status=True)
        if (not row or row.phase != "sealed" or row.request != candidate.request or row.owner != candidate.owner
                or row.number != candidate.number or row.generation != candidate.generation
                or json.loads(row.manifest).get("publication") != binding(candidate)):
            raise Pending
        objects, index = self._open_readback()
        # MySQL JSON may return different spacing and key order. Use the same
        # digest-checked representation as the published receipt.
        item = _verified(objects, index, replace(row, manifest=row.checked_manifest()))
        hits = index.query(item.vectors["embeddings"][0], 1, {row.generation: row.request.doc_id})
        _check_hits(hits, {row.request.doc_id: {c["id"]: c for c in item.chunks}})
        if len(hits) != 1 or hits[0]["physical"] not in item.vectors["ids"]:
            raise Pending

    def execute(self, req: Request) -> ledger.Receipt:
        job = ledger.lookup(req.job_id)
        if not job or job.request != req:
            raise Pending
        if job.status == "ready":
            return job.receipt()
        if job.status == "failed":
            raise ledger.Conflict
        try:
            attempt = ledger.claim(req)
            if ledger.resolve_conflict(attempt):
                raise ledger.Conflict
            try:
                if req.operation == "delete":
                    ledger.seal(attempt)
                else:
                    self._build(attempt)
            except ledger.Conflict:
                raise
            except ValueError:
                ledger.fail(attempt)
                raise ledger.Conflict from None
            return ledger.publish(attempt)
        except ledger.Conflict:
            current = ledger.lookup(req.job_id)
            if current and current.request == req:
                if current.status == "ready":
                    return current.receipt()
                if current.status == "failed":
                    raise
            raise Pending from None
        except Exception:
            raise Pending from None

    def put(self, name: str, data: bytes) -> ledger.Receipt:
        return self.execute(self.submit(job_queue.new_job_id(), name, data))

    def _maintain(self, entry, operation, job_id):
        old = entry.request
        req = Request(job_id, old.doc_id, entry.generation, old.input_sha, operation)
        if operation == "rebuild":
            self.objects.store_input(req, self.objects.source(entry))
        ledger.register(req)
        return self.execute(req)

    def rebuild(self, name: str) -> ledger.Receipt:
        return self._maintain(self._current(name), "rebuild", job_queue.new_job_id())

    def rebuild_all(self, suffix: str = "") -> list[ledger.Receipt]:
        entries = ledger.snapshot().live
        return [self._maintain(r, "rebuild", job_queue.new_job_id()) for r in entries
                if r.request.doc_id.lower().endswith(suffix)]

    def remove(self, name: str, job_id: str) -> ledger.Receipt:
        return self._maintain(self._current(name), "delete", job_id)

    def _current(self, name):
        entries = self.view({name}).books
        if not entries:
            raise FileNotFoundError
        return entries[0]
