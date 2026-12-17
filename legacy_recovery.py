"""Publisher-only reconciliation. No registration, notification or media changes."""

from collections.abc import Callable

import doc_catalog as ledger
from job_state import Pending
from legacy_import import Approval, Review, _checked_job, inspect_import
from publication_access import Membership, _operation, _Policy, _Scope


class Unconfirmed(Pending):
    """No verified registration. A held input proves neither admission nor ownership."""

    def __init__(self, held: bool):
        super().__init__()
        self.held = held


def _read_current(publisher, policy, uid, name, job, body):
    scope = _Scope(policy, uid, "books")
    reader = scope.reader(publisher)
    head = ledger.snapshot()
    current = next((r for r in head.live if r.request.doc_id == name), None)
    if not current or reader.revision != head.revision or current.request.job_id != job:
        raise Pending
    if reader.read(name).source != body or ledger.snapshot().revision != head.revision:
        raise Pending
    scope.current()


def reconcile(publisher, uid: int, body: bytes, reference: int, *,
              approved: Callable[[int], Approval | None], verify: Callable[[int, str], Membership],
              initial: bool = False) -> Review:
    """Only an explicitly unstarted line may enter the ordinary new-document preflight."""
    with _operation():
        policy = _Policy(verify)
        policy.check(uid, "put")
        policy.check(uid, "books")
        policy.check(uid, "status")
        record = approved(reference)
        if type(record) is not Approval or type(record.owner) is not int or record.owner != uid:
            raise PermissionError

        def pinned(ref):
            current = approved(ref)
            if (type(current) is not Approval or type(current.owner) is not int
                    or type(current.size) is not int or current != record):
                raise PermissionError
            return record

        job = _checked_job(record, body)
        command = _Scope(policy, uid, "put", record.name, job)
        registered = ledger.actor_request(uid, job)
        if registered is None:
            held = publisher.staged_input(job)
            if held or initial is not True:
                command.current()
                pinned(reference)
                raise Unconfirmed(held)
        review = inspect_import(publisher, uid, body, reference, approved=pinned, verify=verify,
                                recovery=registered is not None or initial is not True)
        if review.current:
            _read_current(publisher, policy, uid, record.name, job, body)
        command.current()
        pinned(reference)
        return review
