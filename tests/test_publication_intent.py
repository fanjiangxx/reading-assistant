"""Same HTTP bytes, separate arrivals, one admission. No real network or database."""

import json
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from unittest.mock import Mock
from uuid import uuid4

import httpx
import pytest
from catalog_memory import catalog as catalog
from publication_transport import desk as desk
from publication_transport import shared_thread as shared_thread
from test_publisher_lifespan import authenticated as authenticated
from test_publisher_lifespan import channel, headers, status
from test_publisher_lifespan import offline as offline
from test_receipt_deadline import pending
from test_receipt_deadline import queued as queued

import job_queue

NAME = "island.txt"
DATA = b"winter " * 30


def intent():
    return {"Idempotency-Key": str(uuid4())}


def prepare(key, name=NAME, data=DATA):
    multipart = httpx.Request("POST", "/upload", files={"file": (name, data, "text/plain")})
    body = multipart.read()
    return dict(content=body, headers={**key, "Content-Type": multipart.headers["Content-Type"]})


def book(api):
    return api.get("/library?versions=1").json()["books"][0]


def remove(api, key, name=NAME, method="POST"):
    endpoint = "/library/delete" if method == "POST" else "/library"
    return api.request(method, endpoint, params={"doc_id": name}, headers=key)


def lookup(api, key):
    return api.get("/upload/status", headers=key)


def counts(d, c):
    arrivals = sum(m["action"] in {"put", "delete"} for m in c.calls)
    rows, attempts = d.sql.execute("SELECT COUNT(*), SUM(attempt_no) FROM catalog_jobs").fetchone()
    return arrivals, rows, attempts or 0, d.db.snapshot().revision, d.db.publish.call_count, len(d.q.calls)


def public(label, response):
    print("PUBLIC", label, response.status_code, response.headers.get("Retry-After"), response.text)


@pytest.mark.parametrize("copies", [2, 7])
def test_same_upload(offline, monkeypatch, copies):
    d = offline
    key = intent()
    packet = prepare(key)
    with channel(d, monkeypatch) as c:
        replies = [c.api.post("/upload", **packet) for _ in range(copies)]
        print("RECEIVED", copies, counts(d, c))
        assert all(r.status_code == 200 for r in replies)
        assert counts(d, c) == (copies, 1, 1, 1, 1, 0)
        original, = {r.json()["job_id"] for r in replies}
        assert original != key["Idempotency-Key"]
        assert {m["job_id"] for m in c.calls} == {original}
        assert not any(key["Idempotency-Key"] in json.dumps(m) for m in c.calls)
        for answer in [lookup(c.api, key), status(c.api, original)]:
            assert answer.json()["job"]["job_id"] == original
        assert counts(d, c) == (copies, 1, 1, 1, 1, 0)
        public("upload", replies[0])
        public("replay", replies[-1])


def test_double_delete(offline, monkeypatch):
    d = offline
    with channel(d, monkeypatch) as c:
        assert c.api.post("/upload", **prepare(intent())).status_code == 200
        item = book(c.api)
        key = {**intent(), "X-Document-Version": item.get("version", "0" * 64)}
        replies = [remove(c.api, key) for _ in range(2)]
        print("DELETE", [r.status_code for r in replies], counts(d, c))
        assert [r.status_code for r in replies] == [200, 200]
        assert replies[0].json() == replies[1].json()
        assert counts(d, c) == (3, 2, 2, 2, 2, 0)
        job = lookup(c.api, key).json()["job"]
        assert (job["status"], job["operation"], job["doc_id"]) == ("deleted", "delete", NAME)
        assert job["committed"] is job["current"] is True


def test_original_response_never_reaches_client(offline, monkeypatch):
    d = offline
    key = intent()
    packet = prepare(key)
    with channel(d, monkeypatch) as c:
        api = c.api
        transport = api._transport
        original = transport.handle_request

        def drop(request):
            original(request).close()
            raise httpx.ReadError("before public headers")

        with monkeypatch.context() as cut:
            cut.setattr(transport, "handle_request", drop)
            with pytest.raises(httpx.ReadError):
                api.post("/upload", **packet)
        assert counts(d, c) == (1, 1, 1, 1, 1, 0)
    with channel(d, monkeypatch) as fresh:
        result = lookup(fresh.api, key)
        public("only-key", result)
        assert result.status_code == 200
        detail = result.json()["job"]
        assert detail["status"] == "ready"
        assert (detail["operation"], detail["doc_id"], detail["outcome"]) == ("put", NAME, "ready")
        assert detail["committed"] is detail["current"] is True
        assert counts(d, fresh) == (0, 1, 1, 1, 1, 0)
        repeated = fresh.api.post("/upload", **packet)
        assert repeated.json()["job_id"] == result.json()["job"]["job_id"]
        assert counts(d, fresh) == (1, 1, 1, 1, 1, 0)


def test_admitted_concurrent_replay(offline, monkeypatch):
    d = offline
    entered, release = Event(), Event()
    packet = prepare(intent())

    def notify(request):
        entered.set()
        assert release.wait(8)
        return False

    notify_once = Mock(side_effect=notify)
    monkeypatch.setattr(job_queue, "notify", notify_once)
    with channel(d, monkeypatch) as c, ThreadPoolExecutor(1) as pool:
        first = pool.submit(c.api.post, "/upload", **packet)
        try:
            assert entered.wait(5)
            second = c.api.post("/upload", **packet)
        finally:
            release.set()
        result = first.result()
        assert second.status_code == 202
        assert result.status_code == 200
        assert second.json()["job_id"] == result.json()["job_id"]
        notify_once.assert_called_once()
        assert counts(d, c) == (2, 1, 1, 1, 1, 0)


def test_upload_progress_stays_pollable_while_worker_owns_job(desk):
    headers = intent()
    name = "unit.txt"
    job = desk.api.post("/upload", **prepare(headers, name)).json()["job_id"]
    attempt = desk.db.claim(desk.db.lookup(job).request)
    result = desk.api.get("/upload/status", params={"job_id": job}, headers=headers)
    assert result.status_code == 200
    assert attempt.owner not in result.text
    assert result.json()["job"] == {
        "job_id": job, "status": "running", "availability": "unpublished",
        "doc_id": name, "operation": "put", "outcome": "running", "committed": False, "current": False,
    }


def test_queued_seven_arrivals_one_notification(queued, monkeypatch):
    d, permit, confirmed = queued
    key = intent()
    packet = prepare(key)
    with channel(d, monkeypatch) as c:
        replies = [c.api.post("/upload", **packet) for _ in range(7)]
        print("QUEUED", counts(d, c), len(d.q.pending))
        assert len(d.q.pending) == 1
        assert all(r.status_code == 202 for r in replies)
        assert len({r.json()["job_id"] for r in replies}) == 1
        permit.set()
        assert confirmed.wait(5)
        assert lookup(c.api, key).json()["job"]["status"] == "ready"
        assert sum(d.q.acks.values()) == 1
        print("PUBLISHED", counts(d, c)[:5], sum(d.q.acks.values()))
        assert counts(d, c)[:5] == (7, 1, 1, 1, 1)


@pytest.mark.parametrize("change", ["name", "data", "action", "owner", "revoked"])
def test_conflicts(offline, monkeypatch, change):
    key = intent()
    d = offline
    with channel(d, monkeypatch) as c:
        api = c.api
        result = api.post("/upload", **prepare(key))
        assert result.status_code == 200
        if change == "revoked":
            c.deny.add((7, "put"))
        if change == "owner":
            key.update(headers(8))
            assert lookup(api, key).status_code == 403
        if change == "action":
            key["X-Document-Version"] = book(api).get("version", "f" * 64)
            bad = remove(api, key)
        else:
            packet = prepare(key, "bay.txt" if change == "name" else NAME, b"changed" if change == "data" else DATA)
            bad = api.post("/upload", **packet)
        assert bad.status_code == (403 if change in {"owner", "revoked"} else 409)
        assert counts(d, c)[1:] == (1, 1, 1, 1, 0)


def test_never_received_or_unregistered(offline, monkeypatch):
    key = intent()
    with channel(offline, monkeypatch) as c:
        c.fail = "before"
        job = pending(c.api.post("/upload", **prepare(key)))
        c.fail = ""
        assert pending(status(c.api, job)) == job
        unknown = lookup(c.api, key)
        assert unknown.status_code == 503
        assert "job_id" not in unknown.json()
        assert unknown.headers["Retry-After"] == "2"
        assert counts(offline, c) == (1, 0, 0, 0, 0, 0)


@pytest.mark.parametrize("point", ["before", "after", "readback"])
def test_admission_ack_loss(queued, monkeypatch, point):
    d, permit, confirmed = queued
    key = intent()
    events = []

    def fault(sql):
        if sql.startswith("INSERT INTO catalog_jobs"):
            events.append("insert")
        if events == ["insert"] and sql == ("commit" if point == "before" else "committed"):
            events.append("lost")
            raise TimeoutError
        if events == ["insert", "lost"] and sql.startswith("SELECT"):
            events.append("readback")
            if point == "readback":
                raise TimeoutError

    with channel(d, monkeypatch) as c:
        packet = prepare(key)
        d.sql.boundary = fault
        first = c.api.post("/upload", **packet)
        d.sql.boundary = lambda sql: None
        assert events == ["insert", "lost", "readback"]
        assert first.status_code == (202 if point == "after" else 503)
        second = c.api.post("/upload", **packet)
        assert second.json()["job_id"] == first.json()["job_id"]
        assert not d.q.pending
        query = lookup(c.api, key)
        if point == "before":
            assert pending(second)
            assert query.status_code == 503
            assert counts(d, c)[:5] == (2, 0, 0, 0, 0)
        else:
            assert second.status_code == 202
            assert query.json()["job"]["outcome"] == "queued"
            assert counts(d, c)[:5] == (2, 1, 0, 0, 0)


def test_key_shape_and_query_binding(offline, monkeypatch):
    with channel(offline, monkeypatch) as c:
        key = intent()
        for bad in ("", "client-chosen", "A" + str(uuid4())[1:]):
            assert c.api.post("/upload", **prepare({"Idempotency-Key": bad})).status_code == 400
        assert c.api.get("/upload/status", headers=list(key.items()) * 2).status_code == 400
        assert not c.calls
        first = c.api.post("/upload", **prepare(key))
        job = first.json()["job_id"]
        matching = c.api.get("/upload/status", headers=key, params={"job_id": job})
        assert matching.json()["job"]["job_id"] == job
        mismatch = c.api.get("/upload/status", headers=intent(), params={"job_id": job})
        assert mismatch.status_code == 409
        assert "X-FinRAG-Account-Changed" not in mismatch.headers
        assert "job_id" not in mismatch.json()
        assert counts(offline, c) == (1, 1, 1, 1, 1, 0)
