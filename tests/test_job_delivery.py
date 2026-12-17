"""真实路由和消费循环，替身限于权限、文件、存储与传输。"""

import json
import logging
import signal
from unittest.mock import Mock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from test_upload_ownership import BACKUP, DEST, ROOT, upload
from test_upload_ownership import case as case

import job_queue as queue
import worker
from routers import library
from upload_stage import UploadStage

MARK = "private-path-transport-fault"


@pytest.fixture
def api(case, monkeypatch):
    case.queue.inflight.clear()
    case.queue.jobs.clear()
    monkeypatch.setattr(queue, "_blocking_conn", case.queue)
    app = FastAPI()
    from publication_assembly import queue_component
    queue_component(app)
    return TestClient(app)


def status(api, name):
    return api.get("/upload/status", params={"job_id": name})


def send(api, data=b"normal"):
    response = api.post("/upload", files={"file": (DEST.name, data, "text/plain")})
    assert response.status_code == 202
    return response.json()["job_id"]


def drive(monkeypatch, q, before, count):
    handlers = {}
    monkeypatch.setattr(worker.signal, "signal", lambda sig, fn: handlers.update({sig: fn}))
    monkeypatch.setattr(worker, "_stop", False)
    dequeue = queue.dequeue
    taken = []

    def dispatch(timeout):
        item = dequeue(timeout)
        assert item
        taken.append(item["job_id"])
        before(len(taken), item)
        if len(taken) == count:
            handlers[signal.SIGTERM](signal.SIGTERM, None)
        return item

    with monkeypatch.context() as mp:
        mp.setattr(queue, "dequeue", dispatch)
        worker.main()
    return taken


def test_terminal_three_independent_receipts(api, case, monkeypatch):
    q = case.queue
    q.reserve = False
    ids = [send(api) for _ in range(3)]

    def before(n, item):
        q.faults.clear()
        if n <= 2:
            case.files[UploadStage.resume(ROOT, item).path] = b"changed"
        if n > 1:
            q.faults["failed" if n == 2 else "ready"] = TimeoutError(MARK)

    assert drive(monkeypatch, q, before, 3) == ids
    raw = [item["_raw"] for item in q.items]
    assert [q.calls["failed"], q.calls["ready"]] == [2, 1]
    assert [q.acks[x] for x in raw] == [1, 0, 0]
    assert sorted(q.inflight) == sorted(raw[1:])
    assert [status(api, jid).status_code for jid in ids] == [200, 503, 503]
    assert status(api, ids[0]).json()["job"]["status"] == "failed"
    assert len(case.files.publish) == 1
    q.faults.clear()
    assert queue.recover() == 2
    for _ in range(2):
        worker.process(queue.dequeue())
    assert [status(api, jid).json()["job"]["status"] for jid in ids] == ["failed", "failed", "ready"]
    assert [q.acks[x] for x in raw] == [1, 1, 1]
    assert not q.inflight
    assert len(case.files.publish) == 1
    assert case.seen == [b"normal"]


@pytest.mark.parametrize("fault", ["read", "off", "missing-status", "unknown", "corrupt"])
def test_status_unavailable_retriable_not_fake_queued(api, case, monkeypatch, fault):
    jid = send(api)
    row = case.queue.jobs[queue.JOB_PREFIX + jid]
    if fault == "read":
        case.queue.faults["read"] = TimeoutError(MARK)
    elif fault == "off":
        monkeypatch.setenv("FINRAG_REDIS", "off")
    elif fault == "missing-status":
        row.pop("status")
    elif fault == "unknown":
        row["status"] = MARK
    else:
        row["chunks"] = MARK
    response = status(api, jid)
    assert response.status_code == 503
    assert response.json()["job_id"] == jid
    assert response.headers["Retry-After"]
    assert "job" not in response.json()
    assert MARK not in response.text
    worker.process(case.queue.items[0])
    assert not case.seen
    assert not case.queue.acks


def test_status_confirmed_absent_and_legacy_error(api, case):
    assert status(api, "expired").status_code == 404
    case.queue.jobs[queue.JOB_PREFIX + "prior"] = {
        "status": "failed", "filename": "dir/" + MARK, "doc_id": "dir/" + MARK,
        "error": MARK, "mode": MARK,
    }
    response = status(api, "prior")
    assert response.status_code == 200
    assert response.json()["job"]["error"]
    assert MARK not in response.text


def test_original_outage_recovery(api, case, caplog):
    caplog.set_level(logging.INFO)
    jid = send(api)
    case.queue.faults["read"] = TimeoutError(MARK)
    assert status(api, jid).status_code == 503
    case.queue.faults.clear()
    assert status(api, jid).json()["job"]["status"] == "queued"
    assert MARK not in caplog.text


@pytest.mark.parametrize("fault", ["ack", "ack-reply"])
def test_replay_after_ack_and_read_failures_never_republishes(api, case, fault):
    q = case.queue
    jid = send(api)
    item, = q.items
    q.faults[fault] = TimeoutError(MARK)
    worker.process(item)
    assert q.calls[fault] == 1
    assert status(api, jid).json()["job"]["status"] == "ready"
    q.faults.clear()
    if fault == "ack":
        assert queue.recover() == 1
        item = queue.dequeue()
        q.faults["read"] = TimeoutError(MARK)
        worker.process(item)
        assert item["_raw"] in q.inflight
        assert status(api, jid).status_code == 503
        q.faults.clear()
        assert queue.recover() == 1
        worker.process(queue.dequeue())
    else:
        assert queue.recover() == 0
    worker.process(item)
    assert q.acks[item["_raw"]] == 1
    assert not q.inflight
    assert len(case.files.publish) == 1
    assert case.seen == [b"normal"]
    assert status(api, jid).json()["job"]["status"] == "ready"


@pytest.mark.parametrize("alter", ["missing", "read", "payload", "lost-delivery", "claim"])
def test_delivery_requires_registration_and_matching_credential(api, case, alter):
    q = case.queue
    jid = send(api)
    item, = q.items
    if alter == "missing":
        q.jobs.pop(queue.JOB_PREFIX + jid)
    elif alter == "read":
        q.faults["read"] = TimeoutError(MARK)
    elif alter == "payload":
        item["stage"]["previous"] = None
        raw = json.dumps({k: v for k, v in item.items() if k != "_raw"})
        item["_raw"] = raw
        q.inflight[:] = [raw]
    elif alter == "lost-delivery":
        q.inflight.clear()
    else:
        q.faults["running"] = TimeoutError(MARK)
    worker.process(item)
    assert not case.seen
    assert not case.files.deleted
    assert not q.acks
    if alter == "missing":
        assert status(api, jid).status_code == 503


@pytest.mark.parametrize("alter", ["unregistered", "unreadable", "mismatch"])
def test_old_message_cannot_self_register(api, case, alter):
    q = case.queue
    q.register_old("legacy", DEST.name)
    if alter == "unregistered":
        q.jobs.clear()
    elif alter == "unreadable":
        q.faults["read"] = TimeoutError
    else:
        q.jobs[queue.JOB_PREFIX + "legacy"]["doc_id"] = "other"
    worker.process(dict(job_id="legacy", doc_id=DEST.name, path=str(DEST), _raw="legacy"))
    assert not case.seen
    assert not q.acks
    assert q.inflight == ["legacy"]


def test_known_ready_not_flipped_by_registration_error(api, case, monkeypatch, caplog):
    jid = send(api)
    registration = Mock(side_effect=OSError(MARK))
    monkeypatch.setattr(worker.doc_store, "record", registration)
    worker.process(case.queue.items[0])
    assert len(case.files.publish) == 1
    registration.assert_called_once()
    assert status(api, jid).json()["job"]["status"] == "ready"
    assert MARK not in caplog.text


def test_failed_worker_no_technical_details(api, case, monkeypatch, caplog):
    import reindex

    caplog.set_level(logging.INFO)
    jid = send(api)
    monkeypatch.setattr(reindex, "ingest_path", Mock(side_effect=ValueError(MARK)))
    worker.process(case.queue.items[0])
    response = status(api, jid)
    assert response.json()["job"]["status"] == "failed"
    assert MARK not in response.text + caplog.text
    assert MARK not in str(case.queue.jobs)
    assert str(ROOT) not in caplog.text
    assert case.files == {DEST: b"old", BACKUP: b"unrelated"}


def test_enqueue_result_unknown_does_not_claim_queued_or_retry(api, case):
    case.queue.lost = True
    result = upload(b"first")
    jid = json.loads(result.body)["job_id"]
    assert result.status_code == 503
    assert status(api, jid).status_code == 503
    assert not case.seen
    worker.process(case.queue.items[0])
    assert status(api, jid).json()["job"]["status"] == "ready"
    assert case.seen == [b"first"]


@pytest.mark.parametrize("fault", ["marker", "dispatching", "push", "queued"])
def test_full_or_unconfirmed_admission_never_runs_locally(api, case, fault):
    q = case.queue
    q.faults[fault] = MemoryError(MARK)
    response = api.post("/upload", files={"file": (DEST.name, b"draft", "text/plain")})
    assert response.status_code == 503
    assert response.json()["retryable"]
    assert response.headers["Retry-After"]
    assert q.calls[fault] == 1
    assert MARK not in response.text
    assert not case.seen
    assert not case.files.publish
    assert not case.files.deleted
    assert b"draft" in case.files.values()
    if fault != "marker":
        assert status(api, response.json()["job_id"]).status_code == 503


@pytest.mark.parametrize("damage", ["identity", "admission", "missing", "terminal", "orphan"])
def test_structural_corruption_neither_dispatched_nor_acknowledged(api, case, damage):
    q = case.queue
    jid = send(api)
    key = queue.JOB_PREFIX + jid
    row = q.jobs[key]
    if damage == "identity":
        row["doc_id"] = "forged"
    elif damage == "admission":
        q.jobs.pop(next(k for k in q.jobs if k != key))
    elif damage == "missing":
        row.pop("binding")
    elif damage == "terminal":
        row["status"] = "ready"
    else:
        row.update(status="running", phase="working")
    assert status(api, jid).status_code == 503
    worker.process(q.items[0])
    assert not case.seen
    assert not q.acks
    assert not case.files.deleted
    assert not case.files.publish
    assert len(q.inflight) == 1


def test_read_client_error_not_absence(api, case, monkeypatch, caplog):
    jid = send(api)
    unavailable = Mock(side_effect=OSError(MARK))
    monkeypatch.setattr(queue.cache, "client", unavailable)
    response = status(api, jid)
    unavailable.assert_called_once()
    assert response.status_code == 503
    assert MARK not in caplog.text + response.text


def test_invalid_id_not_reflected_or_read(api, case):
    response = status(api, "../" + MARK)
    assert response.status_code == 400
    assert not case.queue.calls
    assert MARK not in response.text


def test_dispatch_and_receipt_preserve_raw_bytes(api, case):
    q = case.queue
    jid = send(api)
    item, = q.items
    raw = item["_raw"].encode()
    q.inflight.clear()
    q.pending.append(raw)
    worker.process(queue.dequeue())
    assert status(api, jid).json()["job"]["status"] == "ready"
    assert q.acks == {raw: 1}
    assert case.seen == [b"normal"]


def test_transient_post_and_sync_errors_do_not_log_payload(api, case, caplog, monkeypatch):
    monkeypatch.setattr(queue.cache, "client", lambda: None)
    monkeypatch.setattr(library, "index_upload", Mock(side_effect=ValueError(MARK)))
    response = upload(b"not indexed")
    assert response.status_code == 500
    assert MARK not in response.body.decode() + caplog.text
    assert str(ROOT) not in caplog.text


def test_ttl_only_after_confirmed_delivery_and_no_loss_on_expired_query(api, case):
    q = case.queue
    jid = send(api)
    item, = q.items
    q.faults["ack"] = TimeoutError
    worker.process(item)
    assert q.calls["ack"] == 1
    assert not q.expiry
    q.now += queue._JOB_TTL + 1
    assert status(api, jid).json()["job"]["status"] == "ready"
    q.faults.clear()
    assert queue.recover() == 1
    worker.process(queue.dequeue())
    assert q.acks == {item["_raw"]: 1}
    assert len(q.expiry) == 2
    q.now += queue._JOB_TTL + 1
    assert status(api, jid).status_code == 404
    assert len(case.files.publish) == 1


def test_legacy_retains_registration_while_unconfirmed(api, case):
    q = case.queue
    q.register_old("prior", DEST.name)
    jid = "prior"
    q.expiry[queue.JOB_PREFIX + jid] = q.now + 1
    q.faults["ready"] = TimeoutError
    item = dict(job_id=jid, doc_id=DEST.name, path=str(DEST), _raw=jid)
    worker.process(item)
    assert q.calls["ready"] == 1
    q.now += queue._JOB_TTL + 1
    q.faults.clear()
    worker.process(item)
    assert status(api, jid).json()["job"]["status"] == "ready"
    assert q.acks == {jid: 1}
    assert case.seen == [b"old"]
    assert not case.files.publish
    assert not case.files.deleted


def test_expiry_setup_fault_cannot_reverse_completion(api, case):
    q = case.queue
    jid = send(api)
    item, = q.items
    q.faults["expire"] = TimeoutError
    worker.process(item)
    assert q.calls["expire"] == 1
    assert q.acks == {item["_raw"]: 1}
    assert status(api, jid).json()["job"]["status"] == "ready"
    assert len(case.files.publish) == 1
