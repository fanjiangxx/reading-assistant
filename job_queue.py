"""上传任务。业务终态写入和本次投递确认是两次独立的条件提交。"""

from __future__ import annotations

import json
import logging
import os
import uuid
from contextlib import contextmanager

import cache
from job_lease import transition
from job_state import (
    TERMINAL,
    Attempt,
    Delivery,
    Pending,
    check_record,
    digest,
    valid_id,
    valid_item,
)

logger = logging.getLogger(__name__)
QUEUE_KEY = "finrag:upload:queue"
PROCESSING_KEY = "finrag:upload:processing"
JOB_PREFIX = "finrag:upload:job:"
_ADMISSION = "finrag:upload:admitted:"
_ISOLATED = "finrag:upload:isolated:"
_JOB_TTL = max(300, int(os.getenv("FINRAG_JOB_TTL", "86400") or "86400"))
_blocking_conn = None


class EnqueueUnknown(Pending):
    """未能确定是否已入队。"""


def new_job_id() -> str:
    return "job-" + uuid.uuid4().hex


def _client():
    if cache.mode() == "off":
        return None
    try:
        return cache.client()
    except Exception:
        raise Pending from None


def _blocking_client():
    global _blocking_conn
    if cache.mode() == "off":
        _blocking_conn = None
        return None
    if _blocking_conn is None:
        import redis
        from redis.backoff import NoBackoff
        from redis.retry import Retry

        _blocking_conn = redis.Redis.from_url(
            cache.url(), decode_responses=False, retry=Retry(NoBackoff(), 0),
            socket_connect_timeout=1, socket_timeout=10, health_check_interval=30,
        )
    return _blocking_conn


@contextmanager
def _watch(conn, *keys):
    if conn is None:
        raise Pending
    try:
        with conn.pipeline() as pipe:
            pipe.watch(*keys)
            yield pipe
    except Pending:
        raise
    except Exception:
        raise Pending from None


def _read(pipe, job_id: str) -> dict | None:
    row = pipe.hgetall(JOB_PREFIX + job_id)
    admission = pipe.hgetall(_ADMISSION + job_id)
    if row == {} and admission == {}:
        return None
    check_record(row)
    if not isinstance(admission, dict) or admission.get("binding") != row.get("binding"):
        raise Pending
    if row["status"] == "running" and int(row["lease_until"]) <= pipe.time()[0]:
        return {**row, "expired": "1"}
    return row


def get_job(job_id: str) -> dict | None:
    if not valid_id(job_id):
        raise Pending
    with _watch(_client(), JOB_PREFIX + job_id, _ADMISSION + job_id) as pipe:
        row = _read(pipe, job_id)
        if row and (row["status"] == "dispatching" or row.get("expired")
                    or row.get("phase") in {"retry", "publishing", "settling"}):
            raise Pending
        return row


def enqueue(job_id: str, path, doc_id: str, *, stage: dict | None = None) -> bool:
    try:
        conn = _client()
    except Pending:
        raise EnqueueUnknown from None
    if conn is None:
        return False
    item = {"job_id": job_id, "path": str(path), "doc_id": doc_id}
    if stage is not None:
        item["stage"] = stage
    raw = json.dumps(item, ensure_ascii=False)
    delivery = Delivery.identify(dict(item, _raw=raw))
    key, marker = JOB_PREFIX + job_id, _ADMISSION + job_id
    try:
        with _watch(conn, key, marker) as pipe:
            if _read(pipe, job_id) is not None:
                raise Pending
            now = pipe.time()[0]
            pipe.multi()
            pipe.hset(marker, mapping={"binding": delivery.binding})
            pipe.hset(key, mapping=dict(status="dispatching", binding=delivery.binding,
                                        filename=doc_id, doc_id=doc_id, created_at=now, updated_at=now))
            pipe.execute()
        with _watch(conn, key, marker) as pipe:
            row = _read(pipe, job_id)
            if not row or not delivery.matches(row) or row["status"] != "dispatching":
                raise Pending
            pipe.multi()
            pipe.lpush(QUEUE_KEY, raw)
            length, = pipe.execute()
            if not isinstance(length, int) or length < 1:
                raise Pending
        with _watch(conn, key, marker) as pipe:
            row = _read(pipe, job_id)
            if not row or not delivery.matches(row):
                raise Pending
            if row["status"] == "dispatching":
                pipe.multi()
                pipe.hset(key, mapping={"status": "queued"})
                pipe.execute()
    except Pending:
        raise EnqueueUnknown from None
    return True


@contextmanager
def _delivery(delivery: Delivery):
    name = delivery.job_id
    keys = JOB_PREFIX + name, _ADMISSION + name, PROCESSING_KEY
    with _watch(_client(), *keys) as pipe:
        row = _read(pipe, name)
        if not row or not delivery.matches(row) or pipe.lpos(PROCESSING_KEY, delivery.raw) is None:
            raise Pending
        yield pipe, row, keys


def current(delivery: Delivery) -> dict:
    with _delivery(delivery) as (_, row, _):
        return row


def claim(delivery: Delivery) -> Attempt:
    with _delivery(delivery) as (pipe, row, keys):
        attempt = transition(pipe, keys, delivery, row)
    saved = current(delivery)
    if Attempt.from_row(delivery, saved) != attempt or saved.get("expired"):
        raise Pending
    return attempt


def set_job(attempt: Attempt, **fields) -> None:
    delivery = attempt.delivery
    with _delivery(delivery) as (pipe, row, keys):
        if fields.get("phase") == "publishing":
            transition(pipe, keys, delivery, row, publishing=attempt)
        else:
            if Attempt.from_row(delivery, row) != attempt:
                raise Pending
            status = fields.get("status", "running")
            if status in TERMINAL:
                if status == "ready" and row["phase"] != "publishing":
                    raise Pending
                fields["phase"] = "done"
            else:
                if fields.get("phase") not in {"retry", "settling"}:
                    raise Pending
                if row["phase"] == "publishing":
                    return
                if row.get("expired") or row["phase"] != "working":
                    raise Pending
            fields.update(status=status, updated_at=pipe.time()[0])
            pipe.multi()
            pipe.hset(JOB_PREFIX + delivery.job_id, mapping=fields)
            pipe.execute()
    if fields.get("status") not in TERMINAL:
        saved = current(delivery)
        if Attempt.from_row(delivery, saved) != attempt or saved["phase"] != fields["phase"]:
            raise Pending


def _expire_confirmed(delivery: Delivery) -> None:
    key, marker = JOB_PREFIX + delivery.job_id, _ADMISSION + delivery.job_id
    try:
        with _watch(_client(), key, marker, PROCESSING_KEY) as pipe:
            row = _read(pipe, delivery.job_id)
            if not row or not delivery.matches(row) or row["status"] not in TERMINAL:
                raise Pending
            if pipe.lpos(PROCESSING_KEY, delivery.raw) is not None:
                return
            pipe.multi()
            pipe.expire(key, _JOB_TTL)
            pipe.expire(marker, _JOB_TTL)
            if pipe.execute() != [True, True]:
                raise Pending
    except Pending:
        logger.warning("已确认任务的保留期限未设定 %s", delivery.job_id)


def ack(delivery: Delivery) -> bool:
    sent = False
    try:
        with _delivery(delivery) as (pipe, row, _):
            if row["status"] not in TERMINAL:
                raise Pending
            pipe.multi()
            pipe.lrem(PROCESSING_KEY, 1, delivery.raw)
            sent = True
            count, = pipe.execute()
    except Pending:
        if not sent:
            raise
    else:
        if count == 1:
            _expire_confirmed(delivery)
            return True
        return False
    name = delivery.job_id
    with _watch(_client(), JOB_PREFIX + name, _ADMISSION + name, PROCESSING_KEY) as pipe:
        row = _read(pipe, name)
        if not row or not delivery.matches(row) or row["status"] not in TERMINAL:
            raise Pending
        if pipe.lpos(PROCESSING_KEY, delivery.raw) is not None:
            return False
        logger.warning("确认回执缺失，复查投递已离开处理中列表 %s", name)
        return False


def _isolate(raw: str | bytes) -> None:
    fingerprint = digest(raw)
    key = _ISOLATED + fingerprint
    marker = {"status": "isolated", "digest": fingerprint}
    conn = _client()
    with _watch(conn, key, PROCESSING_KEY) as pipe:
        if pipe.lpos(PROCESSING_KEY, raw) is None:
            raise Pending
        pipe.multi()
        pipe.hset(key, mapping=marker)
        pipe.execute()
    with _watch(conn, key, PROCESSING_KEY) as pipe:
        if pipe.hgetall(key) != marker or pipe.lpos(PROCESSING_KEY, raw) is None:
            raise Pending
        pipe.multi()
        pipe.lrem(PROCESSING_KEY, 1, raw)
        if pipe.execute() != [1]:
            raise Pending


def dequeue(timeout: int = 5) -> dict | None:
    global _blocking_conn
    try:
        conn = _blocking_client()
        if conn is None:
            return None
        raw = conn.blmove(QUEUE_KEY, PROCESSING_KEY, timeout, src="RIGHT", dest="LEFT")
        if raw is None:
            return None
        try:
            data = json.loads(raw)
        except (ValueError, TypeError, RecursionError):
            data = None
        if not valid_item(data) or "_raw" in data:
            _isolate(raw)
            return None
        return dict(data, _raw=raw)
    except Pending:
        logger.warning("隔离异常消息未确认，保留待查")
        return None
    except Exception:
        _blocking_conn = None
        raise Pending from None


def recover() -> int | None:
    try:
        conn = _client()
        if conn is None:
            return None
        moved = 0
        while conn.lmove(PROCESSING_KEY, QUEUE_KEY, src="RIGHT", dest="LEFT") is not None:
            moved += 1
        return moved
    except Exception:
        logger.warning("暂时无法恢复未确认任务")
        return None


NOTICES = "finrag:catalog:notifications"
IN_PROGRESS = "finrag:catalog:in-progress"


def _notice(req) -> str:
    binding = digest(json.dumps([req.doc_id, req.base, req.operation, req.input_sha]))
    return json.dumps({"job_id": req.job_id, "binding": binding})


def notify(req) -> bool:
    try:
        conn = _client()
        if conn is None:
            return False
        if conn.lpush(NOTICES, _notice(req)) < 1:
            raise Pending
    except Exception:
        raise EnqueueUnknown from None
    return True


def recover_notices():
    conn = _client()
    if conn is None:
        return
    try:
        while cache.mode() != "off" and conn.lmove(IN_PROGRESS, NOTICES, src="RIGHT", dest="LEFT") is not None:
            continue
    except Exception:
        raise Pending from None


def take_notice(timeout=5):
    global _blocking_conn
    try:
        conn = _blocking_client()
        if conn is None:
            return None
        return conn.blmove(NOTICES, IN_PROGRESS, timeout, src="RIGHT", dest="LEFT")
    except Exception:
        _blocking_conn = None
        raise Pending from None


def resolve_notice(raw):
    import doc_catalog

    try:
        text = raw.decode() if isinstance(raw, bytes) else raw
        job = doc_catalog.lookup(json.loads(text)["job_id"])
        if job is None or text != _notice(job.request):
            raise Pending
        return job
    except Exception:
        raise Pending from None


def confirm_notice(raw) -> None:
    if resolve_notice(raw).status not in TERMINAL:
        raise Pending
    try:
        conn = _client()
        if conn is None or conn.lrem(IN_PROGRESS, 1, raw) != 1:
            raise Pending
    except Exception:
        raise Pending from None
