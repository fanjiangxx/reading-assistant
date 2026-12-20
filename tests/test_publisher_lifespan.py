"""Two independent ASGI lifespans on synthetic storage and a private in-memory channel."""

import hashlib
import json
import secrets
import ssl
import time
from contextlib import contextmanager
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock

import httpx
import pytest
from catalog_memory import catalog as catalog
from fastapi.testclient import TestClient
from publication_commands import command, confirmed
from publication_transport import desk as desk
from publication_transport import shared_thread as shared_thread

import auth
import job_queue
import main
import worker
from catalog_objects import PrivateObjects

VERIFY = auth.user_from_request
PAYLOAD = b"island " * 30
PEER = b"synthetic transport identity"


@pytest.fixture
def authenticated(desk, monkeypatch):
    secret = secrets.token_hex()
    monkeypatch.setattr(auth, "_secret", lambda: secret)
    # Synthetic library 7 retains its original keys. Reader 8 gets a separate shelf.
    monkeypatch.setattr("publisher_app.legacy_owner", lambda: 7)
    monkeypatch.setattr(auth, "user_from_request", VERIFY)
    monkeypatch.setattr(auth, "_fetch_user", lambda _, n: user(n))
    monkeypatch.setattr(auth, "ensure_demo_user", lambda: None)
    monkeypatch.setattr(auth, "log_status", lambda: None)
    monkeypatch.setattr(main, "log_langsmith_status", lambda logger: None)
    monkeypatch.setattr(desk.db, "publish", Mock(wraps=desk.db.publish))
    return desk


@pytest.fixture
def offline(authenticated, monkeypatch):
    desk = authenticated
    monkeypatch.setattr(job_queue.cache, "mode", lambda: "off")
    blocked = Mock(side_effect=AssertionError("disabled transport"))
    monkeypatch.setattr(job_queue.cache, "client", blocked)
    yield desk
    blocked.assert_not_called()
    assert not desk.q.calls
    assert not desk.q.acks


def user(n):
    return {"id": n, "username": f"member{n}"}


def headers(n=7, **claims):
    data = {"sub": str(n), "exp": int(time.time()) + 600, **claims}
    if data["exp"] is None:
        del data["exp"]
    encoded = auth.jwt.encode(data, auth._secret(), algorithm=auth.ALGORITHM)
    return {"Authorization": "Bearer " + encoded, auth.ACCOUNT_HEADER: user(n)["username"]}


def send(api, body=PAYLOAD, *, fields=None):
    return api.post("/upload", headers=fields or command(), files={"file": ("unit.txt", body, "text/plain")})


def status(api, job, uid=7):
    return api.get("/upload/status", params={"job_id": job}, headers=headers(uid))


def test_lifespan_refuses_local_service_and_unprovisioned_fallback(offline, monkeypatch):
    for obj in (offline.service, offline.api.app.state.publications):
        with monkeypatch.context() as patch:
            patch.setattr(main.app.state, "publications", obj, raising=False)
            with TestClient(main.app, headers=headers()) as api:
                assert api.get("/library").status_code == 503
                assert send(api).status_code == 503
    assert not offline.db.publish.called


@contextmanager
def channel(d, mp):
    import publication_port
    from publisher_app import create_publisher

    state = SimpleNamespace(peer=PEER, deny=set(), calls=[], fail="", lifecycle=[], scans=0)
    started = Event()
    original, scan = worker.run_catalog, d.db.recoverable

    def recover():
        rows = scan()
        state.scans += 1
        started.set()
        return rows

    def run(service, stop):
        try:
            original(service, stop)
        finally:
            state.lifecycle.append("stopped")

    @contextmanager
    def media():
        state.lifecycle.append("open")
        final = d.files.root / "final"
        staging = d.files.root / "staging"
        d.files.dirs.update({final, staging})
        yield dict(root=final, client=d.index, collection="private", collection_id=str(d.index.id),
                   embeddings=d.index.embed, signature="fixture", dimension=2, parser="parser1",
                   workspace=staging, cold_reader=lambda: (PrivateObjects(final), d.service.index.reopen()))
        state.lifecycle.append("closed")

    def eligible(uid, action):
        if state.fail == "policy":
            raise TimeoutError
        return (uid, action) not in state.deny

    internal = create_publisher(resources=media, eligible=eligible, peer_fingerprint=hashlib.sha256(PEER).hexdigest())

    async def transport(scope, receive, send):
        if scope["type"] == "http" and state.peer:
            tls = {"client_cert_chain": [ssl.DER_cert_to_PEM_cert(state.peer)]}
            scope["extensions"]["tls"] = tls
        await internal(scope, receive, send)

    def forward(req):
        assert req.url.path == "/publication"
        assert req.url.scheme == "https"
        assert "Authorization" not in req.headers
        assert "Cookie" not in req.headers
        assert 0 < req.extensions["timeout"]["read"] <= 30
        state.calls.append(json.loads(req.headers["X-Publication"]))
        if state.fail == "before":
            raise httpx.ConnectTimeout("private address")
        response = private.post(req.url.path, headers=dict(req.headers), content=req.content)
        if state.fail == "after":
            raise httpx.ReadTimeout("private address")
        if isinstance(state.fail, dict):
            return httpx.Response(200, json=state.fail)
        return httpx.Response(response.status_code, headers=dict(response.headers), content=response.content)

    ep = publication_port.Endpoint(d.files.root / "channel", ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT))
    with mp.context() as patch:
        patch.setattr(worker, "run_catalog", run)
        patch.setattr(d.db, "recoverable", recover)
        patch.setattr(main.app.state, "publication_endpoint", ep, raising=False)
        patch.setattr(httpx, "HTTPTransport", lambda **kw: httpx.MockTransport(forward))
        with TestClient(transport, base_url="https://publisher.internal") as private:
            assert started.wait(5)
            assert TestClient(main.app, headers=headers()).get("/library").status_code == 503
            with TestClient(main.app, headers=headers()) as api:
                state.api, state.private = api, private
                yield state
            assert TestClient(main.app, headers=headers()).get("/library").status_code == 503
    assert state.lifecycle == ["open", "stopped", "closed"]


def test_private_books_private_receipts_and_replay(offline, monkeypatch):
    d = offline
    with channel(d, monkeypatch) as case:
        api = case.api
        assert api.post("/publication").status_code == 404
        assert api.get("/library").json() == {"ok": True, "books": []}
        first = send(api)
        assert first.status_code == 200
        assert first.json()["status"] == "ready"
        key = first.json()["job_id"]
        assert status(api, key).json()["job"]["availability"] == "available"
        assert status(api, key, 8).status_code == 403
        books = api.get("/library", headers=headers(8)).json()["books"]
        assert books == []
        books = api.get("/library").json()["books"]
        assert len(books) == 1
        assert books[0]["name"] == "unit.txt"
        assert set(books[0]) == {"name", "path_rel", "suffix", "size", "chunk_count", "updated_at"}
        assert books[0]["path_rel"] == "unit.txt"
        replaced = send(api, b"second " * 30, fields=confirmed(api, "unit.txt")).json()["job_id"]
        assert status(api, key).json()["job"]["status"] == "superseded"
        deletion = confirmed(api, "unit.txt")
        deleted = api.delete("/library?doc_id=unit.txt", headers=deletion).json()
        assert deleted["revision"] == 3
        assert not deleted["removed_file"]
        replay = api.post("/library/delete?doc_id=unit.txt", headers=deletion)
        assert replay.status_code == 200
        assert replay.json() == deleted
        for job in (deleted["job_id"], replaced):
            assert status(api, job).json()["job"]["status"] == "deleted"
        assert api.get("/library").json()["books"] == []
        assert {c["action"] for c in case.calls} == {"books", "status", "put", "delete"}
        assert d.db.snapshot().revision == d.db.publish.call_count == 3
        assert d.index.embed.embed_documents.call_count == 4
        assert case.scans == 1


def test_identity_and_transport_are_independent(offline, monkeypatch):
    with channel(offline, monkeypatch) as case:
        api = case.api
        assert api.get("/library", headers={"Authorization": ""}).status_code == 401
        assert api.get("/library", headers=headers(exp=1)).status_code == 401
        assert api.get("/library", headers=headers(exp=None)).status_code == 403
        assert api.get("/library", headers={auth.ACCOUNT_HEADER: "changed"}).status_code == 409
        assert not case.calls
        case.deny.add((7, "put"))
        api.headers["X-Publication"] = '{"uid":8,"action":"books"}'
        assert api.post("/upload?uid=8&action=books", headers=command(), files={"file": ("unit.txt", PAYLOAD)}).status_code == 403
        assert case.calls[-1]["uid"] == 7
        assert case.calls[-1]["action"] == "put"
        assert time.time() < case.calls[-1]["expires_at"] <= time.time() + 30
        case.deny.clear()
        for case.peer in (None, b"other"):
            assert send(api).status_code == 503
            assert case.private.post("/publication", headers={"X-Client-Cert": "synthetic"}).status_code == 403
        assert not offline.index.calls
        assert not offline.db.snapshot().live
        assert not offline.files.files


def test_reply_loss_and_read_outage_do_not_republish(offline, monkeypatch):
    d = offline
    with channel(d, monkeypatch) as case:
        for case.fail in ("before", "policy", "after"):
            response = send(case.api)
            assert response.status_code == 503
            assert "private address" not in response.text
            job = response.json()["job_id"]
            assert response.json()["retryable"]
            assert response.headers["Retry-After"] == "2"
            assert d.db.publish.call_count == int(case.fail == "after")
        case.fail = ""
        d.index.fail = "values"
        out = status(case.api, job)
        assert out.status_code == 503
        assert out.json()["job_id"] == job
        assert d.db.lookup(job).status == "ready"
        assert d.index.hits
        d.index.fail = None
        case.fail = {"private": "private address"}
        out = status(case.api, job)
        assert out.status_code == 503
        assert "private" not in out.text
        case.fail = ""
        case.deny.add((7, "status"))
        assert status(case.api, job).status_code == 403
        case.deny.clear()
    with channel(d, monkeypatch) as next_boot:
        assert status(next_boot.api, job).json()["job"]["status"] == "ready"
        assert d.db.publish.call_count == d.db.snapshot().revision == 1
        assert d.index.embed.embed_documents.call_count == 2


def test_notified_job_is_published_and_confirmed_once(authenticated, monkeypatch):
    d = authenticated
    permit, acked = Event(), Event()
    move, remove = d.q.blmove, d.q.lrem

    def block(*args, **kwargs):
        if permit.wait(0.05):
            permit.clear()
            return move(*args, **kwargs)
        return None

    def confirm(*args):
        result = remove(*args)
        acked.set()
        return result

    monkeypatch.setattr(d.q, "blmove", block)
    monkeypatch.setattr(d.q, "lrem", confirm)
    with channel(d, monkeypatch) as case:
        result = send(case.api)
        assert result.status_code == 202
        job = result.json()["job_id"]
        assert status(case.api, job).json()["job"]["status"] == "queued"
        assert len(d.q.pending) == 1
        assert not d.db.publish.called
        permit.set()
        assert acked.wait(5)
        assert status(case.api, job).json()["job"]["status"] == "ready"
        assert d.db.publish.call_count == d.db.snapshot().revision == 1
        assert not d.q.pending
        assert not d.q.inflight
        assert sum(d.q.acks.values()) == 1


@pytest.mark.parametrize("point", ["reply", "handoff"])
def test_reopen_consumes_unknown_acceptance_before_status(offline, monkeypatch, point):
    from job_state import Pending

    d = offline
    register = d.db.register_actor

    def uncertain(*args):
        if point == "reply":
            d.sql.interrupt_once("committed", TimeoutError())
        fresh = register(*args)
        if point == "handoff":
            raise Pending
        return fresh

    with channel(d, monkeypatch) as case, monkeypatch.context() as patch:
        patch.setattr(d.db, "register_actor", uncertain)
        response = send(case.api)
        assert response.status_code == (202 if point == "reply" else 503)
        job = response.json()["job_id"]
        assert d.db.lookup(job).status == "queued"
        assert not d.db.publish.called
        assert len(case.calls) == 1
    published = Event()
    publish = d.db.publish

    def committed(*args):
        result = publish(*args)
        published.set()
        return result

    monkeypatch.setattr(d.db, "publish", committed)
    with channel(d, monkeypatch) as restored:
        assert published.wait(5)
        assert not restored.calls
        assert restored.scans == 1
        assert d.db.snapshot().revision == publish.call_count == 1
        assert d.index.embed.embed_documents.call_count == 2
        assert status(restored.api, job).json()["job"]["status"] == "ready"


def test_revocation_during_read_and_abbreviated_expiry(offline, monkeypatch):
    with channel(offline, monkeypatch) as case:
        until = int(time.time()) + 12
        response = case.api.get("/library", headers=headers(exp=until))
        assert response.status_code == 200
        assert case.calls[-1]["expires_at"] == until
        job = send(case.api).json()["job_id"]
        get = offline.index._get

        def revoke(*args, **kwargs):
            data = get(*args, **kwargs)
            case.deny.add((7, "status"))
            return data

        monkeypatch.setattr(offline.index, "_get", revoke)
        out = status(case.api, job)
        assert (7, "status") in case.deny
        assert out.status_code == 403
        assert "unit.txt" not in out.text
        assert offline.db.snapshot().revision == 1


def test_internal_envelope_and_receipts_are_closed(offline, monkeypatch):
    with channel(offline, monkeypatch) as case:
        fields = dict(uid=7, action="books", expires_at=time.time() + 10)
        for changes, code in [({"extra": True}, 400), ({"expires_at": 0}, 403),
                              ({"expires_at": time.time() + 60}, 403),
                              ({"action": "delete"}, 400), ({"uid": True}, 400)]:
            bad = {"X-Publication": json.dumps(fields | changes)}
            assert case.private.post("/publication", headers=bad).status_code == code
        valid = {"X-Publication": json.dumps(fields)}
        assert case.private.post("/publication", headers=valid, content=b"bad").status_code == 400
        assert not offline.index.calls
        assert not offline.db.publish.called
        assert not offline.files.files


@pytest.mark.parametrize("kind", ["incomplete", "history", "internal", "other"])
def test_status_projects_only_matching_public_receipts(offline, monkeypatch, kind):
    with channel(offline, monkeypatch) as case:
        job = send(case.api).json()["job_id"]
        safe = status(case.api, job).json()["job"]
        assert set(safe) == {"job_id", "status", "availability", "filename", "doc_id", "chunks",
                             "total_chunks", "created_at", "updated_at", "mode", "error"}
        if kind == "history":
            case.fail = dict(safe, status="deleted", availability="deleted", committed=True)
        elif kind == "incomplete":
            case.fail = {k: v for k, v in safe.items() if k != "chunks"}
        elif kind == "internal":
            case.fail = dict(safe, manifest="internal", vectors=[], generation="object")
        else:
            case.fail = dict(safe, job_id=job_queue.new_job_id())
        out = status(case.api, job)
        assert out.status_code == 503
        assert out.json()["job_id"] == job
        assert "unit.txt" not in out.text
        assert offline.db.publish.call_count == 1
