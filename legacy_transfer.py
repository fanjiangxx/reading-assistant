"""Trusted, create-only transfer into a separately provisioned publication target."""

from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass
from types import SimpleNamespace
from typing import Literal
from unicodedata import normalize

import doc_catalog as ledger
from catalog_versions import canonical
from job_state import Pending, digest
from legacy_import import Approval, Review, _checked_job
from legacy_recovery import reconcile
from publication_access import Membership, _operation, bind_shared_publications


@dataclass(frozen=True, slots=True)
class Entry:
    reference: int
    record: Approval
    target: Literal["absent"]


def fingerprint(rows: tuple[Entry, ...]) -> str:
    return digest(canonical(["legacy/1", [asdict(row) for row in rows]]))


def _validate(rows, uid, sources, start, pinned):
    if type(rows) is not tuple or not rows or any(type(row) is not Entry for row in rows):
        raise PermissionError
    if not isinstance(pinned, str) or fingerprint(rows) != pinned:
        raise PermissionError
    refs = {r.reference for r in rows}
    if (any(type(i) is not int or i < 1 for i in refs) or len(refs) != len(rows)
            or type(start) is not frozenset or not start <= refs or set(sources) != refs
            or any(type(i) is not int for i in (*sources, *start))):
        raise ledger.Conflict
    names, jobs = set(), set()
    for entry in rows:
        record = entry.record
        if type(record) is not Approval or record.owner != uid or type(record.owner) is not int:
            raise PermissionError
        job = _checked_job(record, sources[entry.reference])
        name = normalize("NFC", record.name).casefold()
        if entry.target != "absent" or name in names or job in jobs:
            raise ledger.Conflict
        names.add(name)
        jobs.add(job)


def _new_only(publisher):
    def admit(*args, check_target, **kwargs):
        def check(request):
            if request.operation != "put" or request.base is not None:
                raise ledger.Conflict
            check_target(request)

        return publisher.admit(*args, check_target=check, **kwargs)

    return SimpleNamespace(admit=admit, execute=publisher.execute, reader=publisher.reader,
                           staged_input=publisher.staged_input)


def _require_current(report):
    if report.outcome == "failed" or (report.outcome == "ready" and not report.current):
        raise ledger.Conflict
    if report.outcome != "ready" or not report.current:
        raise Pending


def transfer(publisher, uid: int, *, verify: Callable[[int, str], Membership],
             approved: Callable[[], tuple[Entry, ...]], pinned: str, sources: Mapping[int, bytes],
             start: frozenset[int] = frozenset()) -> tuple[Review, ...]:
    """The roster and its separately approved fingerprint must come from the maintenance authority."""
    with _operation():
        rows, bodies = approved(), dict(sources)
        _validate(rows, uid, bodies, start, pinned)
        records = {row.reference: row.record for row in rows}

        def current():
            other = approved()
            if other is not rows and (other != rows or fingerprint(other) != pinned):
                raise PermissionError

        def resolve(ref):
            current()
            return records[ref]

        def authorize(actor, action):
            current()
            if type(actor) is not int or actor != uid:
                raise PermissionError
            return verify(actor, action)

        def review(ref, initial=False):
            return reconcile(publisher, uid, bodies[ref], ref, approved=resolve, verify=authorize, initial=initial)

        port = bind_shared_publications(_new_only(publisher), verify=authorize)
        pending = []
        for ref in records:
            report = review(ref, ref in start)
            if report.outcome == "new":
                pending.append(ref)
            else:
                _require_current(report)
        for ref in pending:
            record = resolve(ref)
            job = _checked_job(record, bodies[ref])
            port.upload(uid, job, record.name, bodies[ref], expected="")
            _require_current(review(ref))
        revision = ledger.snapshot().revision
        result = tuple(review(ref) for ref in records)
        for report in result:
            _require_current(report)
        if ledger.snapshot().revision != revision:
            raise Pending
        return result
