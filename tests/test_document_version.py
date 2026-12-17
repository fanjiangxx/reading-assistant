"""Cross-request publication effects on the real public and publisher ASGI routes."""

import json
import re
import ssl
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from unittest.mock import Mock

import httpcore
import httpx
import pytest
from catalog_memory import catalog as catalog
from fastapi.testclient import TestClient
from publication_transport import desk as desk
from publication_transport import shared_thread as shared_thread
from test_delivery_receipt import unsent
from test_publication_intent import DATA, NAME, counts, intent, lookup, prepare, remove
from test_publisher_lifespan import authenticated as authenticated
from test_publisher_lifespan import channel, headers, status
from test_publisher_lifespan import offline as offline
from test_receipt_deadline import clock as clock
from test_receipt_deadline import denied, pending

import job_queue
import main
import publication_port

OTHER = b"summer " * 30
VERSION = "X-Document-Version"


def sample(case, response):
    print("SAMPLE", json.dumps(dict(case=case, status=response.status_code,
          headers={k: response.headers[k] for k in ("Retry-After", "Cache-Control") if k in response.headers},
          body=response.json()), ensure_ascii=False))
    return response


def version(api):
    return api.get("/library?versions=1").json()["books"][0].get("version", "0" * 64)


def confirmed(api):
    return {**intent(), VERSION: version(api)}


def put(api, key, data=DATA):
    return api.post("/upload", **prepare(key, data=data))


def source(d):
    head, = d.db.snapshot().live
    return d.files.files[d.files.root / "final" / head.generation / NAME]


def conflict(response):
    assert response.status_code == 409
    assert "X-FinRAG-Account-Changed" not in response.headers
    assert not response.json()["ok"]


def test_capability_requires_new_publisher_even_empty(offline, monkeypatch):
    with channel(offline, monkeypatch) as c:
        api = c.api
        assert api.get("/library").json() == {"ok": True, "books": []}
        response = sample("empty", api.get("/library?versions=1"))
        assert response.json() == {"ok": True, "books": [], "publication_protocol": 1}
        original = httpx.MockTransport.handle_request
        with monkeypatch.context() as old:
            old.setattr(httpx.MockTransport, "handle_request", lambda *a: httpx.Response(200, json=[]))
            assert api.get("/library?versions=1").status_code == 503
        assert httpx.MockTransport.handle_request == original
        assert put(api, intent()).status_code == 200
        listing = sample("list", api.get("/library?versions=1"))
        item, = listing.json()["books"]
        token = item.pop("version")
        assert re.fullmatch("[0-9a-f]{64}", token)
        assert api.get("/library").json()["books"] == [item]
        assert offline.db.snapshot().live[0].generation not in listing.text
        assert version(api) == token


@pytest.mark.parametrize("method", ["DELETE", "POST", "put"])
def test_stale_first_confirmation(offline, monkeypatch, method):
    d = offline
    with channel(d, monkeypatch) as c:
        api = c.api
        assert put(api, intent()).status_code == 200
        old = confirmed(api)
        assert put(api, confirmed(api), OTHER).status_code == 200
        stale = put(api, old) if method == "put" else remove(api, old, method=method)
        sample("stale-" + method, stale)
        print("STALE", method, counts(d, c), len(d.db.snapshot().live), source(d) == OTHER if d.db.snapshot().live else False)
        conflict(stale)
        assert version(api) != old[VERSION]
        assert source(d) == OTHER
        assert counts(d, c)[1:] == (2, 2, 2, 2, 0)


@pytest.mark.parametrize("headers_missing", ["both", "key", "version", "malformed"])
def test_no_unprotected_delete(offline, monkeypatch, headers_missing):
    d = offline
    with channel(d, monkeypatch) as c:
        assert put(c.api, intent()).status_code == 200
        key = confirmed(c.api)
        if headers_missing in {"both", "key"}:
            key.pop("Idempotency-Key")
        if headers_missing in {"both", "version"}:
            key.pop(VERSION)
        if headers_missing == "malformed":
            key[VERSION] = "bad"
        rejected = remove(c.api, key)
        assert rejected.status_code == (400 if headers_missing == "malformed" else 409)
        assert source(d) == DATA
        assert counts(d, c)[1:] == (1, 1, 1, 1, 0)


def test_new_intent_and_contradictory_version(offline, monkeypatch):
    d = offline
    with channel(d, monkeypatch) as c:
        api = c.api
        first = intent()
        assert put(api, first).status_code == 200
        key = confirmed(api)
        conflict(put(api, intent()))
        conflict(put(api, {**first, VERSION: key[VERSION]}))
        update = put(api, key)
        assert update.status_code == 200
        new = confirmed(api)
        assert new[VERSION] != key[VERSION]
        assert put(api, key).json()["job_id"] == update.json()["job_id"]
        conflict(put(api, {**key, VERSION: new[VERSION]}))
        conflict(put(api, {"Idempotency-Key": key["Idempotency-Key"]}))
        assert source(d) == DATA
        assert counts(d, c)[1:] == (2, 2, 2, 2, 0)


def discard(api, monkeypatch, send, times=1):
    transport = api._transport
    original = transport.handle_request

    def drop(request):
        original(request).close()
        raise httpx.ReadError("lost response")

    with monkeypatch.context() as cut:
        cut.setattr(transport, "handle_request", drop)
        for _ in range(times):
            with pytest.raises(httpx.ReadError):
                send()


def test_all_seven_receipts_lost_then_late_upload(offline, monkeypatch):
    d = offline
    with channel(d, monkeypatch) as c:
        api = c.api
        key = intent()
        packet = prepare(key)
        discard(api, monkeypatch, lambda: api.post("/upload", **packet), 7)
        print("ALL-LOST", counts(d, c))
        assert counts(d, c) == (7, 1, 1, 1, 1, 0)
        original = sample("only-key", lookup(api, key)).json()["job"]
        assert original["current"] is original["committed"] is True
        assert put(api, confirmed(api), OTHER).status_code == 200
        replay = api.post("/upload", **packet)
        conflict(replay)
        job = sample("prior-put", lookup(api, key)).json()["job"]
        assert job["job_id"] == original["job_id"]
        assert job["operation"] == "put"
        assert job["outcome"] == "ready"
        assert job["committed"]
        assert not job["current"]
        assert job["status"] == "superseded"
        assert source(d) == OTHER
        assert counts(d, c) == (9, 2, 2, 2, 2, 0)


def test_old_delete_after_recreation(offline, monkeypatch):
    d = offline
    with channel(d, monkeypatch) as c:
        api = c.api
        key = intent()
        assert put(api, key).status_code == 200
        erase = confirmed(api)
        discard(api, monkeypatch, lambda: remove(api, erase))
        deleted = sample("deleted", lookup(api, erase)).json()["job"]
        assert deleted["operation"] == "delete"
        assert deleted["committed"]
        assert deleted["current"]
        assert deleted["status"] == "deleted"
        retired = sample("retired-put", lookup(api, key)).json()["job"]
        assert retired["operation"] == "put"
        assert not retired["current"]
        replacement = intent()
        assert put(api, replacement, OTHER).status_code == 200
        replay = sample("old-delete", remove(api, erase))
        print("RECREATED", counts(d, c), len(d.db.snapshot().live))
        assert replay.json()["job_id"] == deleted["job_id"]
        assert replay.json()["revision"] == 2
        history = sample("prior-delete", lookup(api, erase)).json()["job"]
        assert history["status"] == "superseded"
        assert not history["current"]
        assert history["outcome"] == "ready"
        assert history["operation"] == "delete"
        assert history["committed"]
        assert put(api, replacement, OTHER).status_code == 200
        conflict(remove(api, {**erase, VERSION: version(api)}))
        assert source(d) == OTHER
        assert counts(d, c)[1:] == (3, 3, 3, 3, 0)


def test_two_intents_one_baseline(offline, monkeypatch):
    d = offline
    entered, release = Event(), Event()
    first_call = True

    def notify(req):
        nonlocal first_call
        if first_call:
            first_call = False
            entered.set()
            assert release.wait(8)
        return False

    with channel(d, monkeypatch) as c, ThreadPoolExecutor(1) as pool:
        api = c.api
        assert put(api, intent()).status_code == 200
        origin = confirmed(api)
        hit = Mock(side_effect=notify)
        monkeypatch.setattr(job_queue, "notify", hit)
        pending_write = pool.submit(put, api, origin)
        try:
            assert entered.wait(5)
            assert put(api, {**intent(), VERSION: origin[VERSION]}, OTHER).status_code == 200
        finally:
            release.set()
        conflict(pending_write.result())
        assert hit.call_count == 2
        assert counts(d, c)[:5] == (3, 3, 3, 2, 2)
        assert source(d) == OTHER
        job = sample("loser", lookup(api, origin)).json()["job"]
        assert job["outcome"] == "failed"
        assert not job["committed"]
        assert not job["current"]


def test_unknown_is_not_unsent(offline, monkeypatch):
    key = intent()
    with TestClient(main.app, headers=headers()) as api:
        unsent = sample("not-sent", put(api, key))
        assert unsent.status_code == 503
        assert unsent.json()["sent"] is False
        assert "job_id" not in unsent.json()
        assert "Retry-After" not in unsent.headers
        unknown = sample("unknown", lookup(api, key))
        assert unknown.status_code == 503
        assert set(unknown.json()) == {"ok", "error", "retryable"}
        assert unknown.headers["Retry-After"] == "2"
    with channel(offline, monkeypatch) as c:
        api = c.api
        c.fail = "after"
        job = pending(sample("unconfirmed", put(api, key)))
        c.fail = ""
        assert status(api, job, 8).status_code == 403
        assert lookup(api, {**key, **headers(8)}).status_code == 403
        assert lookup(api, {**key, **headers(exp=1)}).status_code == 401
        c.deny.add((7, "status"))
        assert lookup(api, key).status_code == 403
        c.deny.clear()
        assert sample("recovered", lookup(api, key)).json()["job"]["job_id"] == job
        assert counts(offline, c)[1:] == (1, 1, 1, 1, 0)


@pytest.mark.parametrize("action", ["put", "delete"])
def test_redelivery_keeps_new_bytes_even_with_all_headers_lost(offline, monkeypatch, action):
    d = offline
    with channel(d, monkeypatch) as c:
        api = c.api
        if action == "put":
            packet = prepare(intent())

            def send():
                return api.post("/upload", **packet)
        else:
            assert put(api, intent()).status_code == 200
            key = confirmed(api)

            def send():
                return remove(api, key)

        discard(api, monkeypatch, send)
        replacement = intent() if action == "delete" else confirmed(api)
        assert put(api, replacement, OTHER).status_code == 200
        replay = send()
        live = source(d) if d.db.snapshot().live else None
        print("REDO", action, replay.status_code, counts(d, c), live == OTHER)
        assert live == OTHER
        effective = 2 if action == "put" else 3
        assert counts(d, c) == (effective + 1, effective, effective, effective, effective, 0)


def test_orphan_is_not_a_fresh_confirmation(offline, monkeypatch):
    d = offline
    register = d.db.register_actor

    def interrupt(*args):
        d.sql.interrupt_once("commit", TimeoutError())
        return register(*args)

    with channel(d, monkeypatch) as c:
        api = c.api
        assert put(api, intent()).status_code == 200
        key = confirmed(api)
        with monkeypatch.context() as fault:
            fault.setattr(d.db, "register_actor", Mock(side_effect=interrupt))
            job = pending(remove(api, key))
            d.db.register_actor.assert_called_once()
        assert pending(status(api, job)) == job
        assert put(api, confirmed(api), OTHER).status_code == 200
        assert pending(remove(api, key)) == job
        assert source(d) == OTHER
        assert counts(d, c) == (4, 2, 2, 2, 2, 0)


@pytest.mark.parametrize("arrival", [129, 130, 131, "before", "after"])
def test_protected_delete_receipt(offline, clock, monkeypatch, arrival):
    d = offline
    with channel(d, monkeypatch) as c:
        api = c.api
        api.headers.update(headers(exp=200))
        assert put(api, intent()).status_code == 200
        key = confirmed(api)
        c.deny.add((7, "delete"))
        denied(remove(api, key))
        c.deny.clear()
        original = httpx.MockTransport.handle_request

        def arrive(client, request):
            response = original(client, request)
            clock.now = arrival
            return response

        with monkeypatch.context() as fault:
            if isinstance(arrival, int):
                fault.setattr(httpx.MockTransport, "handle_request", arrive)
            else:
                c.fail = arrival
            reply = sample("delete-" + str(arrival), remove(api, key, method="DELETE"))
        c.fail = ""
        if arrival == 129:
            assert reply.status_code == 200
        job = reply.json()["job_id"] if arrival == 129 else pending(reply)
        if arrival == "before":
            assert pending(status(api, job)) == job
            assert counts(d, c)[1:] == (1, 1, 1, 1, 0)
            assert source(d) == DATA
        else:
            assert lookup(api, key).json()["job"]["job_id"] == job
            assert status(api, job).json()["job"]["status"] == "deleted"
            assert counts(d, c)[1:] == (2, 2, 2, 2, 0)


@pytest.mark.parametrize(("phase", "end"), [("connect", 100), ("tls", 130), ("connect", 200), ("headers", 100)])
def test_delete_before_delivery(offline, clock, monkeypatch, phase, end):
    with channel(offline, monkeypatch) as c:
        assert put(c.api, intent()).status_code == 200
        key = confirmed(c.api)
    with TestClient(main.app, headers=headers(exp=200)) as api:
        unsent(remove(api, key), "delete")
    endpoint = publication_port.Endpoint(offline.files.root / "channel", ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT))
    monkeypatch.setattr(main.app.state, "publication_endpoint", endpoint, raising=False)

    def fail(*a, **kw):
        clock.now = end
        raise httpcore.ConnectTimeout

    stream = Mock()
    stream.get_extra_info.return_value = None
    stream.write.side_effect = fail
    stream.start_tls.return_value = stream
    if phase == "tls":
        stream.start_tls.side_effect = fail
    connect = Mock(return_value=stream, side_effect=fail if phase == "connect" else None)
    monkeypatch.setattr(httpcore.SyncBackend, "connect_unix_socket", connect)
    with TestClient(main.app, headers=headers(exp=200)) as api:
        reply = remove(api, key)
        connect.assert_called_once()
        assert stream.start_tls.call_count == int(phase != "connect")
        assert stream.write.call_count == int(phase == "headers")
        if end == 200:
            denied(reply)
        elif phase == "headers":
            assert pending(reply)
        else:
            unsent(reply, "delete")
        assert counts(offline, c)[1:] == (1, 1, 1, 1, 0)
