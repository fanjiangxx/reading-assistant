"""Trusted publication side. The HTTP application gets four restricted operations."""

import math
import re
import time
from collections.abc import Callable
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

import db
import doc_catalog as ledger
import ingest_pdf
import job_queue
import published_book
from doc_catalog import Conflict
from job_state import Pending, digest, public_job, valid_id

MAX_UPLOAD_BYTES = 50 * 1024 * 1024


@dataclass(frozen=True, slots=True)
class Grant:
    subject: int
    expires_at: float
    allowed: frozenset[str]
    uploads: frozenset[str] = frozenset()
    deletions: frozenset[str] = frozenset()


class StatusLookup(Protocol):
    def __call__(self, uid: int, job: str, *, details: bool = False) -> dict | None: ...


class Upload(Protocol):
    def __call__(self, uid: int, job: str, name: str, body: bytes, *, expected: str | None = None) -> dict: ...


class Listing(Protocol):
    def __call__(self, uid: int, *, versions: bool = False, reading: published_book.Selection | None = None) -> list[dict] | dict: ...


class Removal(Protocol):
    def __call__(self, uid: int, job: str, name: str, *, expected: str | None = None) -> int | None: ...


@dataclass(frozen=True, slots=True)
class PublicationAccess:
    status: StatusLookup
    upload: Upload
    books: Listing
    remove: Removal


@contextmanager
def _operation():
    try:
        yield
    except (PermissionError, Pending, Conflict):
        raise
    except Exception:
        raise Pending from None


def _active(grant, uid):
    if (not isinstance(grant, Grant) or type(uid) is not int or uid <= 0
            or type(grant.subject) is not int or grant.subject != uid
            or not math.isfinite(grant.expires_at) or time.time() >= grant.expires_at
            or not all(isinstance(s, frozenset) for s in (grant.allowed, grant.uploads, grant.deletions))):
        raise PermissionError
    return grant


def _project(reader, job_id, name, reopen):
    state = reader.status(job_id)
    if state is None:
        return None
    if state["job_id"] != job_id:
        raise Pending
    status, availability = state["status"], state["availability"]
    if status == "ready" and availability in {"superseded", "deleted"}:
        return dict(job_id=job_id, status=availability, availability=availability, committed=True)
    row = dict(status=status, filename=name, doc_id=name)
    if status == "ready" and availability == "available":
        row.update(chunks=len(reader.read(name).chunks), mode="incremental")
        if reopen().revision != reader.revision:
            raise Pending
    elif status not in {"queued", "running", "failed"} or availability != "unpublished":
        raise Pending
    if status == "running":
        return dict(job_id=job_id, status=status)
    return dict(public_job(job_id, row), availability=availability)


def _version(name, generation):
    return digest(f"book/v1/{generation}/{name}")


def _target_check(expected):
    if expected is None:
        return None

    def check(req):
        token = ""
        if req.base:
            with db.transaction() as cur:
                cur.execute("""SELECT j.doc_id, j.operation FROM catalog_versions v
                    JOIN catalog_jobs j ON j.job_id=v.job_id AND j.attempt_no=v.attempt_no
                    WHERE v.generation=%s AND v.phase='published' AND j.status='ready'""", (req.base,))
                row = cur.fetchone()
            if not row or row[0] != req.doc_id:
                raise Pending
            if row[1] != "delete":
                token = _version(req.doc_id, req.base)
        if token != expected or (req.operation == "delete" and not token):
            raise Conflict

    return check


def _read(reader, selection):
    name = selection.doc_id
    _validate(name, "books")
    head = ledger.snapshot()
    if reader.revision != head.revision:
        raise Pending
    receipt = next((r for r in head.live if r.request.doc_id == name), None)
    if receipt is None:
        return {"absent": name}
    if name not in reader.documents:
        raise PermissionError
    token = _version(name, receipt.generation)
    if selection.version and selection.version != token:
        raise Conflict
    if selection.part in {"inventory", "matches", "stamp", "proof"}:
        return published_book.retrieval(reader, selection, token)
    return published_book.project(reader.read(name), selection, token)


def _books(reader, versions):
    result = []
    if versions:
        head = ledger.snapshot()
        if reader.revision != head.revision:
            raise Pending
        tokens = {r.request.doc_id: _version(r.request.doc_id, r.generation) for r in head.live}
    names = reader.documents
    for name in names:
        item = reader.read(name)
        result.append(dict(name=name, path_rel=name, suffix=Path(name).suffix.lower(),
                           size=len(item.source), chunk_count=len(item.chunks), updated_at=""))
        if versions:
            result[-1]["version"] = tokens[name]
    if reader.documents != names:
        raise PermissionError
    if versions:
        if ledger.snapshot().revision != reader.revision:
            raise Pending
        return {"publication_protocol": 1, "books": result}
    return result


@dataclass(frozen=True, slots=True)
class Membership:
    subject: int
    action: str
    expires_at: float


@dataclass(frozen=True, slots=True)
class _Policy:
    verify: Callable[[int, str], Membership | Grant]
    reserve: Callable | None = None
    owned: Callable | None = None

    def check(self, uid, action):
        if type(uid) is not int or uid <= 0:
            raise PermissionError
        ticket = self.verify(uid, action)
        if self.owned is not None:
            return _active(ticket, uid)
        if (not isinstance(ticket, Membership) or ticket.action != action or type(ticket.subject) is not int
                or ticket.subject != uid or type(ticket.expires_at) not in (float, int)
                or not math.isfinite(ticket.expires_at) or ticket.expires_at <= time.time()):
            raise PermissionError
        return ticket


def _validate(name, action):
    if not isinstance(name, str) or not 0 < len(name) <= 255 or name.strip() != name:
        raise Conflict
    if name in {".", ".."} or re.search(r"[/\\:\x00-\x1f]", name):
        raise Conflict
    if action == "put":
        suffix = Path(name).suffix.lower()
        if (suffix not in {".pdf", ".txt", ".md", ".markdown", ".epub", ".docx", ".pptx"}
                or len(name) > 180 + len(suffix) or name.startswith((".", "_"))
                or not re.fullmatch(r"[\w.\-]+", name)):
            raise Conflict


class _Scope:
    def __init__(self, policy, uid, action, name=None, job=None):
        self.policy, self.uid, self.action, self.job = policy, uid, action, job
        until = time.time() + 30
        initial = policy.check(uid, action)
        self.deadline = min(until, initial.expires_at)
        self.missing = False
        if action == "books":
            with db.transaction() as cur:
                db.require_account(cur, uid)
            requested = frozenset(r.request.doc_id for r in ledger.snapshot().live)
        else:
            if not valid_id(job):
                raise PermissionError
            if action == "status":
                prior = ledger.actor_request(uid, job)
                if prior is None:
                    # Only a separately scoped legacy lookup can establish an authorized absence.
                    name = policy.owned(uid, job) if policy.owned else None
                    if not name:
                        raise Pending
                    self.missing = True
                else:
                    name = prior.doc_id
            _validate(name, action)
            requested = frozenset({name})
        self.name = name
        self.allowed = requested & initial.allowed if isinstance(initial, Grant) else requested
        self._allowed(initial)
        if action != "status" and ingest_pdf.list_data_files():
            raise published_book.LegacyLibrary

    def _allowed(self, ticket):
        if time.time() >= self.deadline:
            raise PermissionError
        if isinstance(ticket, Grant):
            if self.action == "put" and self.name not in ticket.uploads:
                raise PermissionError
            if self.action == "delete" and self.name not in ticket.deletions:
                raise PermissionError
            allowed = self.allowed & ticket.allowed
        else:
            allowed = self.allowed
        if self.name is not None and self.name not in allowed:
            raise PermissionError
        return allowed

    def current(self):
        return self._allowed(self.policy.check(self.uid, self.action))

    def preflight(self):
        self.current()
        if self.policy.reserve is not None:
            accepted = self.policy.reserve(self.uid, self.job, self.name, self.action)
            if type(accepted) is not bool:
                raise Pending
            if not accepted or self.policy.owned(self.uid, self.job) != self.name:
                raise PermissionError

    def confirm(self):
        self.current()
        if self.policy.owned and self.policy.owned(self.uid, self.job) != self.name:
            raise PermissionError
        return True

    def belongs(self, uid, job):
        if uid != self.uid or job != self.job:
            return False
        if self.policy.owned and self.policy.owned(uid, job) != self.name:
            return False
        req = ledger.actor_request(uid, job)
        if self.missing:
            if req:
                raise Pending
            return True
        if not req:
            raise Pending
        return req.doc_id == self.name

    def reader(self, publisher):
        return publisher.reader(self.uid, self.allowed, current=lambda uid: self.current(),
                                expires_at=self.deadline, job_access=self.belongs)

    def result(self, publisher, *, details=False):
        def reopen():
            return self.reader(publisher)

        reader = reopen()
        info = _project(reader, self.job, self.name, reopen)
        if details:
            info = _details(self.job, self.name, reader.revision, info)
        if not self.belongs(self.uid, self.job):
            raise PermissionError
        self.current()
        if (info is None) != self.missing or (self.missing and publisher.staged_input(self.job)):
            raise Pending
        return info


def _details(job, name, revision, info):
    row = ledger.lookup(job, for_status=True)
    if not row or not info or row.request.doc_id != name:
        raise Pending
    receipt = row.receipt()
    if row.status != ("ready" if info.get("committed") else info["status"]):
        raise Pending
    head = ledger.snapshot()
    if head.revision != revision:
        raise Pending
    current = False
    if receipt:
        latest = next((r for r in head.entries if r.request.doc_id == name), None)
        if latest is None:
            raise Pending
        current = receipt == latest
        if row.request.operation == "delete" and not current:
            info.update(status="superseded", availability="superseded")
    return dict(receipt=info, operation=row.request.operation, doc_id=name, outcome=row.status, current=current)


def _bind(publisher, policy):
    def status(uid, job, *, details=False):
        with _operation():
            return _Scope(policy, uid, "status", job=job).result(publisher, details=details)

    def upload(uid, job, name, body, *, expected=None):
        if not isinstance(body, bytes) or not 0 < len(body) <= MAX_UPLOAD_BYTES:
            raise ValueError("上传内容无效")
        with _operation():
            scope = _Scope(policy, uid, "put", name, job)
            req, fresh = publisher.admit(uid, job, name, "put", body, check_target=_target_check(expected),
                                         preflight=scope.preflight, authorize=scope.confirm)
            scope.confirm()
            sync = fresh and not job_queue.notify(req)
            if sync:
                publisher.execute(req)
            info = scope.result(publisher)
            if sync and info["status"] == "ready":
                info.update(added_chunks=info["chunks"], mode="sync-fallback")
            return info

    def books(uid, *, versions=False, reading=None):
        with _operation():
            scope = _Scope(policy, uid, "books")
            reader = scope.reader(publisher)
            if reading:
                result = _read(reader, reading)
                names = set() if "absent" in result else {reading.doc_id}
                if ledger.snapshot().revision != reader.revision:
                    raise Pending
            else:
                result = _books(reader, versions)
                names = {row["name"] for row in (result["books"] if versions else result)}
            with db.transaction() as cur:
                db.require_account(cur, uid)
            if not names <= scope.current():
                raise PermissionError
            return result

    def remove(uid, job, name, *, expected=None):
        with _operation():
            scope = _Scope(policy, uid, "delete", name, job)
            try:
                req, fresh = publisher.admit(uid, job, name, "delete", None, check_target=_target_check(expected),
                                             preflight=scope.preflight, authorize=scope.confirm)
            except FileNotFoundError:
                scope.current()
                if expected is not None and any(r.request.doc_id == name for r in ledger.snapshot().entries):
                    raise Conflict from None
                return None
            scope.confirm()
            receipt = publisher.execute(req) if fresh else ledger.receipt(req)
            if not receipt:
                if ledger.status(req) == "failed":
                    raise Conflict
                raise Pending
            if scope.result(publisher)["status"] not in {"deleted", "superseded"}:
                raise Pending
            return receipt.revision

    return PublicationAccess(status, upload, books, remove)


def bind_shared_publications(publisher, *, verify) -> PublicationAccess:
    """Trusted publisher only. verify(uid, action) is a local, request-bound eligibility check."""
    if not callable(verify):
        raise TypeError("缺少账号校验")
    with _operation(), db.transaction() as cur:
        db.require_catalog_actors(cur)
    return _bind(publisher, _Policy(verify))


def bind_publications(publisher, *, grant, reserve, owned_document) -> PublicationAccess:
    """Compatibility for pre-scoped adapters. Callbacks only narrow access, never commit ownership."""
    if not all(callable(fn) for fn in (grant, reserve, owned_document)):
        raise TypeError("缺少范围校验")
    return _bind(publisher, _Policy(lambda uid, action: grant(uid), reserve, owned_document))
