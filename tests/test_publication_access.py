"""Exercise the restricted publication adapter through the real library routes."""

import time
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from catalog_memory import catalog as catalog
from fastapi import FastAPI
from fastapi.testclient import TestClient
from publication_commands import command, confirmed, pending, unsent
from publication_transport import desk as desk
from publication_transport import run_one, upload
from publication_transport import shared_thread as shared_thread
from starlette.datastructures import Headers

import auth
import job_queue
from job_state import Pending
from publication_intent import intent_job
from routers import library, security

A, B = "first.txt", "second.txt"
OLD, NEW = b"alpha " * 20, b"bravo " * 20


def status(d, job):
    return d.api.get("/upload/status", params={"job_id": job})


def revision(d):
    current = d.db.snapshot().revision
    assert sum(q.startswith("UPDATE catalog_clock SET revision=") for q in d.sql.commands) == current
    return current


def authenticated(d, mp):
    app = FastAPI()
    app.include_router(library.router)
    app.add_exception_handler(security.AuthenticationRequired, security.unauthenticated_response)
    identity = SimpleNamespace(user={"id": 7, "username": "reader"})
    mp.setattr(auth, "user_from_request", lambda request: identity.user)
    d.api = TestClient(app)
    return identity


@pytest.mark.parametrize("assembly", ["absent", "none", "writer"])
def test_no_implicit_trust_or_legacy_fallback(desk, monkeypatch, assembly):
    authenticated(desk, monkeypatch)
    if assembly != "absent":
        desk.api.app.state.publications = desk.service if assembly == "writer" else None
    forbidden = Mock(side_effect=AssertionError("unexpected fallback"))
    monkeypatch.setattr(job_queue, "get_job", forbidden)
    monkeypatch.setattr(library.UploadStage, "create", forbidden)
    monkeypatch.setattr(library.cache, "get_json", forbidden)
    monkeypatch.setattr(library, "remove_document", forbidden)
    resp = upload(desk, OLD, A)
    unsent(resp)
    pending(status(desk, "known"), "known")
    assert desk.api.get("/library").status_code == 503
    removal = desk.api.delete("/library", params={"doc_id": A}, headers=command())
    unsent(removal)
    forbidden.assert_not_called()
    assert not desk.files.files
    assert not desk.q.pending
    assert not desk.index.calls


def mount(d, mp, names):
    from publication_access import Grant, bind_publications

    identity = authenticated(d, mp)
    identity.allowed = {7: set(names), 8: set(names)}
    identity.write = set(names)
    identity.delete = set(names)
    identity.expiry = time.time() + 180
    identity.jobs = {}

    def grant(uid):
        return Grant(uid, identity.expiry, frozenset(identity.allowed[uid]),
                     frozenset(identity.write), frozenset(identity.delete))

    def reserve(uid, job, name, operation):
        if job in identity.jobs:
            return False
        identity.jobs[job] = (uid, name)
        return True

    def owned(uid, job):
        who, name = identity.jobs.get(job, (None, None))
        return name if who == uid else None

    identity.grant = Mock(side_effect=grant)
    identity.reserve = Mock(side_effect=reserve)
    identity.owned = Mock(side_effect=owned)
    identity.port = bind_publications(d.service, grant=identity.grant,
                                      reserve=identity.reserve, owned_document=identity.owned)
    d.api.app.state.publications = identity.port
    return identity


@pytest.fixture
def access(desk, monkeypatch):
    return mount(desk, monkeypatch, {A, B})


def test_upload_progress_stays_pollable_while_worker_owns_job(desk, monkeypatch):
    mount(desk, monkeypatch, {A})
    headers = command()
    job = upload(desk, OLD, A, headers=headers).json()["job_id"]
    attempt = desk.db.claim(desk.db.lookup(job).request)
    result = desk.api.get("/upload/status", params={"job_id": job}, headers=headers)
    assert result.status_code == 200
    assert attempt.owner not in result.text
    assert result.json()["job"] == {
        "job_id": job, "status": "running", "availability": "unpublished",
        "doc_id": A, "operation": "put", "outcome": "running", "committed": False, "current": False,
    }


@pytest.mark.parametrize("sync", [True, False])
def test_commit_requires_a_readable_head_and_no_reissue(desk, monkeypatch, access, sync):
    if sync:
        monkeypatch.setattr(job_queue.cache, "mode", lambda: "off")
    native, get = desk.db.publish, desk.index._get
    commits, faults = [], []

    def after(attempt):
        result = native(attempt)
        commits.append(result)
        return result

    def outage(**kwargs):
        if commits:
            faults.append(True)
            raise TimeoutError("private-control")
        return get(**kwargs)

    monkeypatch.setattr(desk.db, "publish", after)
    with monkeypatch.context() as mp:
        mp.setattr(desk.index, "_get", outage)
        post = upload(desk, OLD, A)
        job = post.json()["job_id"]
        if sync:
            pending(post, job)
            assert faults
            assert not desk.q.pending
        else:
            assert post.status_code == 202
            assert post.json()["status"] == "queued"
            assert status(desk, job).json()["job"]["status"] == "queued"
            run_one(desk, monkeypatch)
        before = len(faults)
        pending(status(desk, job), job)
        assert len(faults) > before
        assert desk.db.lookup(job).status == "ready"
    result = status(desk, job).json()["job"]
    assert result["doc_id"] == A
    assert result["chunks"] == 2
    assert result["status"] == "ready"
    assert result["availability"] == "available"
    assert revision(desk) == 1
    assert len(commits) == 1
    assert sum(desk.q.acks.values()) == int(not sync)
    assert desk.index.embed.embed_documents.call_count == 1
    desk.index.embed.embed_query.assert_not_called()


def test_version_history_does_not_reopen_old_books(desk, monkeypatch, access):
    monkeypatch.setattr(job_queue.cache, "mode", lambda: "off")
    first = upload(desk, OLD, A).json()
    assert (first["status"], first["added_chunks"], first["mode"]) == ("ready", 2, "sync-fallback")
    job = first["job_id"]
    assert access.port.status(7, job)["availability"] == "available"
    desk.service.rebuild(A)
    assert access.port.status(7, job)["status"] == "superseded"
    latest = upload(desk, NEW, A, headers=confirmed(desk.api, A)).json()["job_id"]
    removed = desk.api.post("/library/delete", params={"doc_id": A}, headers=confirmed(desk.api, A)).json()
    assert not removed["removed_file"]
    assert removed["revision"] == 4
    desk.index.calls.clear()
    for key in (job, latest, removed["job_id"]):
        obj = status(desk, key).json()["job"]
        assert obj == dict(job_id=key, status="deleted", availability="deleted", committed=True)
    assert desk.api.get("/library").json()["books"] == []
    assert not desk.index.calls
    desk.service.put(A, OLD)
    for key in (job, latest, removed["job_id"]):
        obj = status(desk, key).json()["job"]
        assert obj["status"] == obj["availability"] == "superseded"
        assert obj["committed"]
        assert "chunks" not in obj
        assert desk.db.lookup(key).status == "ready"
    assert revision(desk) == 5
    assert desk.index.embed.embed_documents.call_count == 4


def test_identity_scope_and_owner_are_independent(desk, monkeypatch, access):
    job = upload(desk, OLD, A).json()["job_id"]
    run_one(desk, monkeypatch)
    desk.service.put(B, NEW)
    update = confirmed(desk.api, A)
    deletion = confirmed(desk.api, A)
    desk.index.calls.clear()
    access.user = {"id": 8, "username": "other"}
    assert status(desk, job).status_code == 403
    assert desk.api.get("/upload/status", params={"job_id": job, "uid": 7},
                        headers={auth.ACCOUNT_HEADER: "reader"}).status_code == 409
    access.user = {"id": 7, "username": "reader"}
    access.allowed[7].clear()
    assert status(desk, job).status_code == 403
    assert upload(desk, NEW, A, headers=update).status_code == 403
    assert desk.api.get("/library").json()["books"] == []
    assert not desk.index.calls
    access.allowed[7].add(A)
    access.write.clear()
    access.delete.clear()
    assert upload(desk, NEW, A, headers={**update, **command()}).status_code == 403
    assert desk.api.delete("/library", params={"doc_id": A}, headers=deletion).status_code == 403
    assert [r["name"] for r in desk.api.get("/library").json()["books"]] == [A]
    access.expiry = time.time() - 1
    assert status(desk, job).status_code == 403
    access.user = None
    assert status(desk, job).status_code == upload(desk, NEW, A, headers={**update, **command()}).status_code == 401
    assert revision(desk) == 2
    assert access.reserve.call_count == 1


def test_unconfirmed_enqueue_and_failed_worker_result(desk, monkeypatch, access):
    desk.q.lost = True
    post = upload(desk, b"   ", A)
    job = post.json()["job_id"]
    pending(post, job)
    assert not desk.index.calls
    assert status(desk, job).json()["job"]["status"] == "queued"
    run_one(desk, monkeypatch)
    res = status(desk, job).json()["job"]
    assert res["status"] == "failed"
    assert res["error"]
    assert sum(desk.q.acks.values()) == 1
    assert revision(desk) == 0


def test_status_is_scoped_even_if_the_document_binding_is_wrong(desk, monkeypatch, access):
    job = upload(desk, OLD, A).json()["job_id"]
    run_one(desk, monkeypatch)
    access.jobs[job] = (7, B)
    desk.index.calls.clear()
    assert status(desk, job).status_code == 403
    assert not desk.index.calls
    access.jobs["absent"] = (7, A)
    assert status(desk, "absent").status_code == 404
    access.owned.side_effect = TimeoutError("private-control")
    pending(status(desk, job), job)
    assert not desk.index.calls


def test_revocation_during_read_suppresses_the_result(desk, monkeypatch, access):
    job = upload(desk, OLD, A).json()["job_id"]
    run_one(desk, monkeypatch)
    get = desk.index._get

    def revoke(**kw):
        access.allowed[7].clear()
        return get(**kw)

    monkeypatch.setattr(desk.index, "_get", revoke)
    response = status(desk, job)
    assert response.status_code == 403
    assert A not in response.text
    assert desk.db.lookup(job).status == "ready"


def test_no_upload_when_reservation_is_denied_or_timed_out(desk, access):
    access.reserve.side_effect = lambda *args: False
    assert upload(desk, OLD, A).status_code == 403
    access.reserve.side_effect = TimeoutError("private-control")
    res = upload(desk, OLD, A)
    pending(res, res.json()["job_id"])
    assert not desk.files.files
    assert not desk.q.pending
    assert not desk.index.calls


def test_invalid_payloads_never_reach_authority(desk, access):
    assert upload(desk, b"", A).status_code == 400
    assert upload(desk, OLD, "bad.ext").status_code == 400
    assert status(desk, "bad/job").status_code == 400
    access.reserve.assert_not_called()
    access.owned.assert_not_called()
    assert not desk.files.files
    assert not desk.q.pending


def test_read_port_minimizes_data_and_denies_stale_auth(desk, access):
    port = access.port
    res = port.upload(7, "local", A, OLD)
    assert res["status"] == "queued"
    assert res["job_id"] == "local"
    assert not any(hasattr(port, k) for k in ("index", "objects", "view", "execute", "reader", "service"))
    with pytest.raises(PermissionError):
        port.status(8, "local")
    with pytest.raises(PermissionError):
        port.upload(0, "second", B, NEW)
    access.grant.side_effect = TimeoutError("private-control")
    with pytest.raises(Pending):
        port.status(7, "local")


def test_lost_commit_reply_requires_only_status_not_second_publication(desk, monkeypatch, access):
    monkeypatch.setattr(job_queue.cache, "mode", lambda: "off")
    publish = desk.db.publish
    replies = []

    def lose_reply(attempt):
        replies.append(publish(attempt))
        raise TimeoutError("private-control")

    monkeypatch.setattr(desk.db, "publish", lose_reply)
    response = upload(desk, OLD, A)
    job = response.json()["job_id"]
    pending(response, job)
    assert replies == [desk.db.lookup(job).receipt()]
    for _ in range(2):
        assert status(desk, job).json()["job"]["availability"] == "available"
    assert revision(desk) == len(replies) == 1
    desk.index.embed.embed_query.assert_not_called()
    desk.index.embed.embed_documents.assert_called_once()


def test_head_change_during_metadata_read_cannot_report_ready(desk, monkeypatch, access):
    job = upload(desk, OLD, A).json()["job_id"]
    run_one(desk, monkeypatch)
    get = desk.index._get
    observed = []

    def replace(**kw):
        result = get(**kw)
        observed.append(True)
        if len(observed) == 2:
            desk.service.put(A, NEW)
        return result

    with monkeypatch.context() as mp:
        mp.setattr(desk.index, "_get", replace)
        pending(status(desk, job), job)
    assert revision(desk) == 2
    assert status(desk, job).json()["job"]["availability"] == "superseded"


@pytest.mark.parametrize("bad", [{"status": "ready", "availability": "available", "job_id": "foreign"},
                                 {"status": "ready", "availability": "unknown", "job_id": "local"},
                                 {"status": "invalid", "availability": "unpublished", "job_id": "local"}])
def test_damaged_status_cannot_become_a_receipt(desk, monkeypatch, access, bad):
    from catalog_reader import Reader

    access.jobs["local"] = (7, A)
    monkeypatch.setattr(Reader, "status", lambda *args: bad)
    pending(status(desk, "local"), "local")
    assert not desk.index.calls


def test_pending_reservation_never_dispatches(desk, access):
    access.reserve.side_effect = lambda *args: None
    reply = upload(desk, OLD, A)
    assert reply.status_code == 503
    pending(reply, reply.json()["job_id"])
    assert not desk.files.files
    assert not desk.q.pending


def test_job_cannot_publish_to_a_different_owner(desk, monkeypatch, access):
    reserve = access.reserve.side_effect

    def revoke(*args):
        assert reserve(*args)
        access.write.clear()
        return True

    access.reserve.side_effect = revoke
    assert upload(desk, OLD, A).status_code == 403
    access.reserve.side_effect = reserve
    access.write.add(A)
    fields = command()
    job = intent_job(SimpleNamespace(headers=Headers(fields)))
    assert job
    access.jobs[job] = (8, A)
    response = upload(desk, NEW, A, headers=fields)
    assert response.status_code == 403
    access.reserve.assert_called_with(7, job, A, "put")
    assert "job_id" not in response.json()
    assert not desk.db.recoverable()
    assert revision(desk) == 0
    assert not desk.q.calls
    assert not desk.index.calls
    assert not desk.files.files
    assert not desk.q.pending
    assert access.jobs[job] == (8, A)


def test_ill_typed_and_empty_direct_commands_are_never_registered(desk, access, monkeypatch):
    monkeypatch.setattr(library, "MAX_UPLOAD_BYTES", 5)
    assert upload(desk, OLD, A).status_code == 413
    with pytest.raises(ValueError, match="上传内容无效"):
        access.port.upload(7, "empty", A, b"")
    with pytest.raises(ValueError, match="上传内容无效"):
        access.port.upload(7, "not-bytes", A, "wrong")
    access.reserve.assert_not_called()
    assert not desk.files.files
