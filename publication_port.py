"""Four publication operations over a provisioned, mutually authenticated local channel."""

import json
import math
import re
import ssl
import time
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Literal

import httpx
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter

import published_book
from doc_catalog import Conflict
from job_state import FAILED_MESSAGE, Pending, valid_id
from publication_access import PublicationAccess


class NotSent(Pending):
    """No command could have reached the publisher."""


@dataclass(frozen=True, slots=True)
class Endpoint:
    socket: Path | None
    tls: ssl.SSLContext
    port: int | None = None
    peer: str | None = None


class _Wire(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False, frozen=True)


class Command(_Wire):
    uid: int = Field(gt=0)
    expires_at: float
    action: Literal["books", "put", "delete", "status"]
    job_id: str | None = None
    name: str | None = None
    details: bool = False
    versions: bool = False
    reading: published_book.Selection | None = None
    expected: str | None = Field(default=None, pattern=r"^(?:[0-9a-f]{64})?$")

    def check(self):
        if ((self.action == "books") != (self.job_id is None)
                or (self.job_id is not None and not valid_id(self.job_id))
                or (self.action in {"put", "delete"}) != (self.name is not None)):
            raise ValueError("invalid operation")
        if self.reading and (self.action != "books" or self.versions):
            raise ValueError("invalid selection")
        if self.versions and self.action != "books":
            raise ValueError("invalid listing")
        if self.expected is not None and self.action not in {"put", "delete"}:
            raise ValueError("invalid target")
        if self.action in {"put", "delete"} and (
            self.expected is None or not re.fullmatch("op-[0-9a-f]{60}", self.job_id or "")
        ):
            raise Conflict
        if self.action == "delete" and not self.expected:
            raise Conflict
        if self.details and self.action != "status":
            raise ValueError("invalid query")
        now = time.time()
        if not now < self.expires_at <= now + 30:
            raise PermissionError


class _Book(_Wire):
    name: str = Field(pattern=r"^[^/\\:\x00-\x1f]+$")
    path_rel: str
    suffix: str
    size: int = Field(ge=0)
    chunk_count: int = Field(ge=0)
    updated_at: Literal[""]


class _VersionedBook(_Book):
    version: str = Field(pattern=r"^[0-9a-f]{64}$")


class _Listing(_Wire):
    publication_protocol: int = Field(ge=1, le=1)
    books: list[_VersionedBook]


class _Running(_Wire):
    job_id: str
    status: Literal["running"]


class _History(_Wire):
    job_id: str
    status: Literal["deleted", "superseded"]
    availability: Literal["deleted", "superseded"]
    committed: bool


class _Job(_Wire):
    job_id: str
    status: Literal["queued", "failed", "ready"]
    availability: Literal["available", "unpublished"]
    filename: str = Field(pattern=r"^[\w.\-]+$")
    doc_id: str
    chunks: int = Field(ge=0)
    added_chunks: int = Field(default=0, ge=0)
    total_chunks: int = Field(ge=0)
    created_at: int
    updated_at: int
    mode: Literal["", "incremental", "full", "sync-fallback"]
    error: str


_RECEIPT = TypeAdapter(Annotated[_Running | _History | _Job, Field(discriminator="status")])
_BOOKS = TypeAdapter(list[_Book])


class _Details(_Wire):
    receipt: dict
    operation: Literal["put", "delete"]
    doc_id: str = Field(pattern=r"^[^/\\:\x00-\x1f]+$")
    outcome: Literal["queued", "running", "failed", "ready"]
    current: bool


def _checked_details(cmd, result):
    data = _Details.model_validate(result)
    receipt = _job_result(cmd, data.receipt)
    if not receipt or receipt.get("doc_id", data.doc_id) != data.doc_id:
        raise Pending
    status = receipt["status"]
    committed = data.outcome == "ready"
    if data.outcome != ("ready" if receipt.get("committed") else status):
        raise Pending
    if data.current and not committed:
        raise Pending
    if committed:
        if data.operation == "delete":
            if status != ("deleted" if data.current else "superseded"):
                raise Pending
        elif data.current != (status == "ready"):
            raise Pending
    return data.model_dump()


def public_result(cmd, result):
    if cmd.reading:
        return published_book.checked(cmd.reading, result)
    if cmd.details:
        return _checked_details(cmd, result)
    if cmd.action == "books":
        listing = _Listing.model_validate(result) if cmd.versions else None
        books = listing.books if listing else _BOOKS.validate_python(result, strict=True)
        if any(b.path_rel != b.name or b.suffix != Path(b.name).suffix.lower() for b in books):
            raise Pending
        return listing.model_dump() if listing else [b.model_dump() for b in books]
    if result is None and cmd.action in {"status", "delete"}:
        return None
    if cmd.action == "delete":
        if type(result) is not int or result < 1:
            raise Pending
        return result
    return _job_result(cmd, result)


def _job_result(cmd, result):
    job = _RECEIPT.validate_python(result, strict=True)
    if job.job_id != cmd.job_id:
        raise Pending
    if isinstance(job, _History) and (job.availability != job.status or not job.committed):
        raise Pending
    if isinstance(job, _Job):
        if (job.filename != job.doc_id or (cmd.name and job.filename != cmd.name)
                or job.error != (FAILED_MESSAGE if job.status == "failed" else "")
                or job.availability != ("available" if job.status == "ready" else "unpublished")):
            raise Pending
        if "added_chunks" in job.model_fields_set and (
            cmd.action != "put" or job.status != "ready" or job.added_chunks != job.chunks
        ):
            raise Pending
    return job.model_dump(exclude_unset=True)


_CONNECTION_FAILURES = {
    "connection.connect_tcp.failed",
    "connection.connect_unix_socket.failed",
    "connection.start_tls.failed",
}


def _exchange(client, cmd, body):
    phases = []

    def trace(event, info):
        phases.append(event)

    try:
        data = cmd.model_dump(exclude_defaults=True)
        data.update(job_id=cmd.job_id, name=cmd.name)
        metadata = json.dumps(data, separators=(",", ":"))
        reply = client.post("/publication", headers={"X-Publication": metadata, "Host": "publisher.internal"},
                            content=body, extensions={"sni_hostname": "publisher.internal", "trace": trace},
                            timeout=max(0.001, min(30, cmd.expires_at - time.time())))
        if reply.status_code == 403 and reply.headers.get("X-Publication-Result") == "denied":
            raise PermissionError
        if reply.status_code == 412 and reply.headers.get("X-Publication-Result") == "legacy":
            raise published_book.LegacyLibrary
        if reply.status_code == 409 and (cmd.action in {"put", "delete"} or cmd.reading):
            raise Conflict
        if reply.status_code != 200:
            raise Pending
        return public_result(cmd, reply.json())
    except (PermissionError, Conflict, published_book.LegacyLibrary):
        raise
    except (httpx.HTTPError, ValueError, TypeError, RuntimeError, OSError):
        if phases and phases[-1] in _CONNECTION_FAILURES and all(p.startswith("connection.") for p in phases):
            raise NotSent from None
        raise Pending from None


def _check_receipt(cmd, account_expiry):
    now = time.time()
    if now >= account_expiry:
        raise PermissionError
    if now >= cmd.expires_at:
        raise Pending


def _send(client, cmd, body, account_expiry):
    cmd.check()
    try:
        result = _exchange(client, cmd, body)
    except NotSent:
        if time.time() >= account_expiry:
            raise PermissionError from None
        raise
    except (Pending, Conflict):
        _check_receipt(cmd, account_expiry)
        raise
    _check_receipt(cmd, account_expiry)
    return result


def _bind(client, uid, identity):
    if (not isinstance(identity, tuple) or len(identity) != 2 or type(identity[0]) is not int
            or identity[0] != uid or type(identity[1]) not in (int, float)
            or not math.isfinite(identity[1])):
        raise PermissionError
    until = min(identity[1], time.time() + 30)

    def invoke(subject, action, job=None, name=None, body=b"", *, details=False, versions=False, expected=None, reading=None):
        if type(subject) is not int or subject != uid:
            raise PermissionError
        cmd = Command(uid=uid, expires_at=until, action=action, job_id=job, name=name,
                      details=details, versions=versions, expected=expected, reading=reading)
        if reading and reading.part == "matches":
            body = reading.question.encode("utf-8")
        return _send(client, cmd, body, identity[1])

    return PublicationAccess(
        status=lambda u, j, *, details=False: invoke(u, "status", j, details=details),
        upload=lambda u, j, n, data, *, expected=None: invoke(u, "put", j, n, data, expected=expected),
        books=lambda u, *, versions=False, reading=None: invoke(u, "books", versions=versions, reading=reading),
        remove=lambda u, j, n, *, expected=None: invoke(u, "delete", j, n, expected=expected),
    )


@contextmanager
def open_port(endpoint):
    if endpoint is None:
        yield None
        return
    if (not isinstance(endpoint, Endpoint) or endpoint.peer is not None
            or endpoint.tls.verify_mode != ssl.CERT_REQUIRED or not endpoint.tls.check_hostname):
        raise ValueError("发布通道配置无效")
    if endpoint.socket is not None and endpoint.socket.is_absolute() and endpoint.port is None:
        url, uds = "https://publisher.internal", str(endpoint.socket)
    elif endpoint.socket is None and type(endpoint.port) is int and 1 <= endpoint.port <= 65535:
        url, uds = f"https://127.0.0.1:{endpoint.port}", None
    else:
        raise ValueError("发布通道地址无效")
    transport = httpx.HTTPTransport(uds=uds, verify=endpoint.tls, trust_env=False, retries=0)
    with httpx.Client(transport=transport, trust_env=False, follow_redirects=False, base_url=url) as client:
        yield lambda uid, identity: _bind(client, uid, identity)
