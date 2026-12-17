"""MySQL publication authority. Preserve every generation, including retired and frozen ones."""

import json
from contextlib import contextmanager
from dataclasses import dataclass
from uuid import uuid4

import db
from catalog_versions import Assets, Candidate, Request, canonical, verify
from job_state import LEASE_SECONDS, Pending, digest, valid_id


class Conflict(ValueError):
    """The request, attempt or baseline no longer owns this transition."""


class _Unconfirmed(Pending):
    pass


@contextmanager
def _sql():
    try:
        with db.transaction() as cur:
            yield cur
    except db.CommitUnknown:
        raise _Unconfirmed from None
    except (Conflict, Pending, PermissionError):
        raise
    except Exception:
        raise Pending from None


@dataclass(frozen=True)
class Receipt:
    request: Request
    generation: str
    revision: int
    manifest: str


@dataclass(frozen=True)
class Snapshot:
    revision: int
    entries: tuple[Receipt, ...]

    @property
    def live(self) -> tuple[Receipt, ...]:
        return tuple(entry for entry in self.entries if entry.request.operation != "delete")


_FIELDS = """
    j.job_id, j.doc_id, j.base_generation, j.input_sha, j.operation,
    j.status, j.attempt_no, v.owner_token, v.generation, v.phase, v.manifest, v.proof_sha, v.revision
"""


@dataclass(frozen=True)
class _Record:
    request: Request
    status: str
    number: int
    owner: str | None
    generation: str | None
    phase: str | None
    manifest: str | None
    proof: str | None
    revision: int | None

    def check(self):
        valid = {"queued": {None}, "running": {"building", "sealed"}, "failed": {"frozen"}, "ready": {"published"}}
        if self.phase not in valid.get(self.status, ()):
            raise Pending
        if self.status == "queued":
            if self.number or self.owner or self.generation:
                raise Pending
        else:
            Candidate(self.request, self.number, self.owner, self.generation)
        if (self.revision is not None) != (self.status == "ready"):
            raise Pending
        if self.phase in {"sealed", "published"}:
            self.checked_manifest()

    def checked_manifest(self) -> str:
        data = json.loads(self.manifest)
        text = canonical(data)
        if digest(text) != self.proof or data["generation"] != self.generation:
            raise Pending
        if data["doc_id"] != self.request.doc_id or data["operation"] != self.request.operation:
            raise Pending
        if self.request.operation != "delete" and data["source"] != self.request.input_sha:
            raise Pending
        return text

    def receipt(self) -> Receipt | None:
        if self.status != "ready":
            return None
        if self.revision < 1:
            raise Pending
        return Receipt(self.request, self.generation, self.revision, self.checked_manifest())


def _record(row) -> _Record:
    record = _Record(Request(*row[:5]), *row[5:])
    record.check()
    return record


def _job(cur, req: Request, *, lock=False) -> _Record | None:
    cur.execute(
        f"""SELECT {_FIELDS} FROM catalog_jobs j
        LEFT JOIN catalog_versions v ON v.job_id=j.job_id AND v.attempt_no=j.attempt_no
        WHERE j.job_id=%s""" + (" FOR UPDATE" if lock else ""),
        (req.job_id,),
    )
    row = cur.fetchone()
    if row is None:
        if lock:
            raise Conflict
        return None
    record = _record(row)
    if record.request != req:
        raise Conflict
    return record


def _owned(cur, attempt: Candidate, *, lock=True) -> _Record:
    job = _job(cur, attempt.request, lock=lock)
    if job is None or (job.number, job.owner, job.generation) != (attempt.number, attempt.owner, attempt.generation):
        raise Conflict
    return job


def _one(cur, sql, params):
    cur.execute(sql, params)
    if cur.rowcount != 1:
        raise Conflict


def register(req: Request) -> str:
    with _sql() as cur:
        cur.execute(
            """INSERT INTO catalog_jobs (job_id, doc_id, base_generation, input_sha, operation, status)
            VALUES (%s,%s,%s,%s,%s,'queued') ON DUPLICATE KEY UPDATE job_id=job_id""",
            (req.job_id, req.doc_id, req.base, req.input_sha, req.operation),
        )
        cur.execute("SELECT actor_user_id FROM catalog_jobs WHERE job_id=%s FOR UPDATE", (req.job_id,))
        if cur.fetchone() != (None,):
            raise Conflict
        return _job(cur, req, lock=True).status


def _actor_request(cur, uid, job_id, *, lock=False):
    suffix = " FOR UPDATE" if lock else ""
    db.require_account(cur, uid, lock=lock)
    cur.execute("""SELECT actor_user_id, doc_id, base_generation, input_sha, operation
                   FROM catalog_jobs WHERE job_id=%s""" + suffix, (job_id,))
    row = cur.fetchone()
    if row is None:
        return None
    if row[0] != uid or row[4] not in ("put", "delete"):
        raise PermissionError
    return Request(job_id, *row[1:])


def actor_request(uid: int, job_id: str) -> Request | None:
    with _sql() as cur:
        return _actor_request(cur, uid, job_id)


def register_actor(uid: int, req: Request, authorize) -> bool:
    if req.operation not in ("put", "delete"):
        raise PermissionError
    try:
        with _sql() as cur:
            prior = _actor_request(cur, uid, req.job_id, lock=True)
            if authorize() is not True:
                raise PermissionError
            if prior is not None:
                if prior != req:
                    raise Conflict
                return False
            _one(cur, """INSERT INTO catalog_jobs
                 (actor_user_id, job_id, doc_id, base_generation, input_sha, operation, status)
                 VALUES (%s,%s,%s,%s,%s,%s,'queued')""",
                 (uid, req.job_id, req.doc_id, req.base, req.input_sha, req.operation))
            if _actor_request(cur, uid, req.job_id, lock=True) != req or _job(cur, req, lock=True).status != "queued":
                raise Pending
            if authorize() is not True:
                raise PermissionError
            return True
    except _Unconfirmed:
        if actor_request(uid, req.job_id) != req:
            raise Pending from None
        return False


def status(req: Request) -> str | None:
    with _sql() as cur:
        job = _job(cur, req)
        return job.status if job else None


def receipt(req: Request) -> Receipt | None:
    """Lookup a committed job even after a later generation superseded it."""
    with _sql() as cur:
        job = _job(cur, req)
        return job.receipt() if job else None


def claim(req: Request) -> Candidate:
    with _sql() as cur:
        previous = _job(cur, req, lock=True)
        _one(cur, """UPDATE catalog_jobs SET status='running', attempt_no=attempt_no+1,
             lease_until=UNIX_TIMESTAMP()+%s WHERE job_id=%s AND
             (status='queued' OR (status='running' AND lease_until<=UNIX_TIMESTAMP()))""",
             (LEASE_SECONDS, req.job_id))
        if previous.generation:
            _one(cur, """UPDATE catalog_versions SET phase='frozen'
                 WHERE generation=%s AND phase IN ('building','sealed')""", (previous.generation,))
        attempt = Candidate(req, previous.number + 1, uuid4().hex, uuid4().hex)
        _one(cur, """INSERT INTO catalog_versions (generation, job_id, attempt_no, owner_token, phase)
             VALUES (%s,%s,%s,%s,'building')""",
             (attempt.generation, req.job_id, attempt.number, attempt.owner))
        return attempt


def seal(attempt: Candidate, expected: Assets | None = None, observed: Assets | None = None, query_ids=None):
    manifest = verify(attempt, expected, observed, query_ids)
    with _sql() as cur:
        if _owned(cur, attempt).phase != "building":
            raise Conflict
        _one(cur, """UPDATE catalog_versions SET phase='sealed', manifest=%s, proof_sha=%s
             WHERE generation=%s AND phase='building' AND EXISTS
             (SELECT 1 FROM catalog_jobs WHERE job_id=%s AND lease_until>UNIX_TIMESTAMP())""",
             (manifest, digest(manifest), attempt.generation, attempt.request.job_id))


def _finish(cur, attempt, state):
    _one(cur, """UPDATE catalog_jobs SET status=%s, lease_until=NULL
         WHERE job_id=%s AND attempt_no=%s AND status='running' AND lease_until>UNIX_TIMESTAMP()""",
         (state, attempt.request.job_id, attempt.number))


def fail(attempt: Candidate):
    """Seal a known build failure. A missing commit reply is never a reason to call this."""
    with _sql() as cur:
        if _owned(cur, attempt).status != "running":
            raise Conflict
        _freeze(cur, attempt)


def _freeze(cur, attempt):
    _one(cur, "UPDATE catalog_versions SET phase='frozen' WHERE generation=%s", (attempt.generation,))
    _finish(cur, attempt, "failed")


def _baseline(cur, attempt: Candidate) -> int | None:
    req = attempt.request
    cur.execute("SELECT revision FROM catalog_clock WHERE slot=1 FOR UPDATE")
    revision = cur.fetchone()[0] + 1
    cur.execute(
        f"""SELECT {_FIELDS} FROM catalog_heads h
        LEFT JOIN catalog_versions v ON h.generation=v.generation
        LEFT JOIN catalog_jobs j ON j.job_id=v.job_id AND j.attempt_no=v.attempt_no
        WHERE h.doc_id=%s FOR UPDATE""", (req.doc_id,),
    )
    row = cur.fetchone()
    current = _record(row) if row else None
    if current and (current.request.doc_id != req.doc_id or current.status != "ready" or current.revision >= revision):
        raise Pending
    if req.base != (current.generation if current else None):
        return None
    if req.operation != "put":
        if current.request.operation == "delete" or current.request.input_sha != req.input_sha:
            return None
    return revision


def resolve_conflict(attempt: Candidate) -> bool:
    """Reject provably stale work before another expensive private build."""
    with _sql() as cur:
        if _owned(cur, attempt).status != "running":
            raise Conflict
        if _baseline(cur, attempt) is not None:
            return False
        _freeze(cur, attempt)
        return True


def _advance(cur, attempt: Candidate, revision: int):
    req = attempt.request
    _one(cur, "UPDATE catalog_clock SET revision=%s WHERE slot=1", (revision,))
    if req.base is None:
        _one(cur, "INSERT INTO catalog_heads (doc_id, generation) VALUES (%s,%s)", (req.doc_id, attempt.generation))
    else:
        _one(cur, "UPDATE catalog_heads SET generation=%s WHERE doc_id=%s AND generation=%s",
             (attempt.generation, req.doc_id, req.base))


def publish(attempt: Candidate) -> Receipt:
    """Only sealed versions may advance the directory. On lost reply, read once on the primary."""
    try:
        with _sql() as cur:
            job = _owned(cur, attempt)
            if job.status == "ready":
                return job.receipt()
            if job.phase != "sealed":
                raise Conflict
            revision = _baseline(cur, attempt)
            if revision is None:
                _freeze(cur, attempt)
            else:
                _advance(cur, attempt, revision)
                _one(cur, """UPDATE catalog_versions SET phase='published', revision=%s
                     WHERE generation=%s AND phase='sealed'""", (revision, attempt.generation))
                _finish(cur, attempt, "ready")
                return Receipt(attempt.request, attempt.generation, revision, job.checked_manifest())
        raise Conflict
    except _Unconfirmed:
        try:
            with _sql() as cur:
                confirmed = _owned(cur, attempt, lock=False).receipt()
        except Conflict:
            raise Pending from None
        if confirmed is None:
            raise Pending from None
        return confirmed


def snapshot() -> Snapshot:
    """One consistent read. Keep this immutable view for the entire request."""
    with _sql() as cur:
        cur.execute(f"""SELECT c.revision, h.doc_id, {_FIELDS}
            FROM catalog_clock c LEFT JOIN catalog_heads h ON c.slot=1
            LEFT JOIN catalog_versions v ON h.generation=v.generation
            LEFT JOIN catalog_jobs j ON j.job_id=v.job_id AND j.attempt_no=v.attempt_no
            WHERE c.slot=1 ORDER BY h.doc_id""")
        rows = cur.fetchall()
        if not rows:
            raise Pending
        revision = rows[0][0]
        entries = []
        for _, name, *row in rows:
            if name is not None:
                entry = _record(row).receipt()
                if entry is None or entry.request.doc_id != name:
                    raise Pending
                entries.append(entry)
        if max((e.revision for e in entries), default=0) != revision:
            raise Pending
        return Snapshot(revision, tuple(entries))


def lookup(job_id: str, *, for_status: bool = False, internal=False) -> _Record | None:
    if not valid_id(job_id):
        raise Conflict
    with _sql() as cur:
        cur.execute(f"""SELECT {_FIELDS}, j.lease_until>UNIX_TIMESTAMP(), j.actor_user_id FROM catalog_jobs j
            LEFT JOIN catalog_versions v ON v.job_id=j.job_id AND v.attempt_no=j.attempt_no
            WHERE j.job_id=%s""", (job_id,))
        row = cur.fetchone()
        if not row:
            return None
        if internal and row[-1] is not None:
            raise Conflict
        record = _record(row[:-2])
        if for_status and record.status == "running" and not row[-2]:
            raise Pending
        return record


def recoverable() -> list[Request]:
    with _sql() as cur:
        cur.execute("""SELECT job_id, doc_id, base_generation, input_sha, operation FROM catalog_jobs
            WHERE status='queued' OR (status='running' AND lease_until<=UNIX_TIMESTAMP())
            ORDER BY job_id""")
        return [Request(*row) for row in cur.fetchall()]


def caption_slot(attempt: Candidate, policy: str, limit: int, *, refund=False) -> bool:
    req = attempt.request
    key = digest(canonical([req.doc_id, req.input_sha, policy]))
    with _sql() as cur:
        if _owned(cur, attempt).phase != "building":
            raise Conflict
        cur.execute("""INSERT INTO catalog_caption_budget (scope_sha, used_slots) VALUES (%s,0)
                     ON DUPLICATE KEY UPDATE scope_sha=scope_sha""", (key,))
        if refund:
            _one(cur, """UPDATE catalog_caption_budget SET used_slots=used_slots-1
                 WHERE scope_sha=%s AND used_slots>0""", (key,))
            return True
        cur.execute("""UPDATE catalog_caption_budget SET used_slots=used_slots+1
            WHERE scope_sha=%s AND used_slots<%s AND EXISTS
            (SELECT 1 FROM catalog_jobs WHERE job_id=%s AND lease_until>UNIX_TIMESTAMP())""",
            (key, limit, req.job_id))
        return cur.rowcount == 1
