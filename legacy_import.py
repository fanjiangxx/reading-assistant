"""Read-only publisher preflight for an independently approved, immutable legacy source."""

from collections.abc import Callable
from dataclasses import dataclass
from typing import Literal

from starlette.requests import Request

import doc_catalog as ledger
from job_state import Pending, digest
from publication_access import (
    MAX_UPLOAD_BYTES,
    Membership,
    _operation,
    _Policy,
    _Scope,
    _validate,
)
from publication_intent import intent_job


@dataclass(frozen=True, slots=True)
class Approval:
    owner: int
    name: str
    sha256: str
    size: int
    key: str


@dataclass(frozen=True, slots=True)
class Review:
    outcome: Literal["new", "queued", "running", "ready", "failed"]
    job_id: str | None = None
    current: bool = False


def _checked_job(record, body):
    _validate(record.name, "put")
    if (len(record.name) > 180 or type(record.size) is not int or not 0 < record.size <= MAX_UPLOAD_BYTES
            or type(body) is not bytes or len(body) != record.size or digest(body) != record.sha256
            or not isinstance(record.key, str)):
        raise ledger.Conflict
    try:
        return intent_job(Request({"type": "http", "headers": [(b"idempotency-key", record.key.encode("ascii"))]}))
    except ValueError:
        raise ledger.Conflict from None


def _review(publisher, policy, uid, job, record, recovery):
    prior = ledger.actor_request(uid, job)
    if prior is not None:
        if (prior.operation != "put" or prior.doc_id != record.name or prior.input_sha != record.sha256
                or prior.base is not None):
            raise ledger.Conflict
        info = _Scope(policy, uid, "status", job=job).result(publisher, details=True)
        return Review(info["outcome"], job, info["current"])
    if recovery is not False or publisher.staged_input(job):
        raise Pending
    if any(r.request.doc_id == record.name for r in ledger.snapshot().entries):
        raise ledger.Conflict
    return Review("new")


def inspect_import(publisher, uid: int, body: bytes, reference: int, *,
                   verify: Callable[[int, str], Membership], approved: Callable[[int], Approval | None],
                   recovery: bool) -> Review:
    """Resolve the source in a trusted roster. A new review grants no right to bypass normal admission."""
    with _operation():
        policy = _Policy(verify)
        policy.check(uid, "put")
        record = approved(reference)
        if type(record) is not Approval or type(record.owner) is not int or record.owner != uid:
            raise PermissionError
        job = _checked_job(record, body)
        scope = _Scope(policy, uid, "put", record.name, job)
        result = _review(publisher, policy, uid, job, record, recovery)
        current = approved(reference)
        if type(current) is not Approval or type(current.owner) is not int or current != record:
            raise PermissionError
        scope.current()
        return result
