"""Request-scoped authority over a shared library, with real catalog HTTP routes."""

import time
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from catalog_memory import catalog as catalog
from publication_commands import confirmed
from publication_transport import desk as desk
from publication_transport import run_one, upload
from publication_transport import shared_thread as shared_thread
from test_catalog_admission import poll

import job_queue
import publication_access as access
from job_state import Pending
from routers import security

NAME = "new-book.md"
DATA = b"chapter " * 15


@pytest.fixture
def member(desk, monkeypatch):
    session = SimpleNamespace(uid=7, expiry=time.time() + 120, granted=True, calls=[])

    def verify(uid, action):
        session.calls.append((uid, action))
        if session.granted and uid == session.uid:
            return access.Membership(uid, action, session.expiry)
        return None

    session.verify = Mock(side_effect=verify)
    monkeypatch.setattr(security.auth, "user_from_request", lambda r: {"id": session.uid, "username": "member"})
    session.port = access.bind_shared_publications(desk.service, verify=session.verify)
    desk.api.app.state.publications = session.port
    return session


def test_shared_new_title_but_private_receipts_survive_restart(desk, member, monkeypatch):
    assert desk.api.get("/library").json()["books"] == []
    result = upload(desk, DATA, NAME)
    job = result.json()["job_id"]
    assert result.status_code == 202
    run_one(desk, monkeypatch)
    desk.api.app.state.publications = access.bind_shared_publications(desk.new(), verify=member.verify)
    member.uid = 8
    assert [b["name"] for b in desk.api.get("/library").json()["books"]] == [NAME]
    denied = poll(desk, job)
    assert denied.status_code == 403
    assert NAME not in denied.text
    member.uid = 7
    assert poll(desk, job).json()["job"]["availability"] == "available"
    member.granted = False
    assert poll(desk, job).status_code == desk.api.get("/library").status_code == 403
    assert desk.db.snapshot().revision == 1


def test_same_identity_replays_without_dispatch_or_delete(desk, member, monkeypatch):
    port = member.port
    original = port.upload(7, "put", NAME, DATA)
    assert port.upload(7, "put", NAME, DATA) == original
    raw, = desk.q.pending
    member.uid = 8
    with pytest.raises(PermissionError):
        port.upload(8, "put", NAME, DATA)
    member.uid = 7
    with pytest.raises(desk.db.Conflict):
        port.upload(7, "put", NAME, b"another")
    with pytest.raises(desk.db.Conflict):
        port.upload(7, "put", "different.md", DATA)
    with pytest.raises(desk.db.Conflict):
        port.remove(7, "put", NAME)
    run_one(desk, monkeypatch)
    assert desk.q.acks[raw] == 1
    assert port.upload(7, "put", NAME, DATA)["status"] == "ready"
    assert port.remove(7, "rm", NAME) == 2
    assert port.status(7, "put")["status"] == "deleted"
    assert port.remove(7, "rm", NAME) == 2
    desk.service.put(NAME, b"revived")
    new = access.bind_shared_publications(desk.new(), verify=member.verify)
    assert new.remove(7, "rm", NAME) == 2
    assert new.upload(7, "put", NAME, DATA)["status"] == "superseded"
    assert new.status(7, "rm")["status"] == "superseded"
    assert desk.db.snapshot().revision == 3
    assert not desk.q.pending
    assert desk.index.embed.embed_documents.call_count == 2


@pytest.mark.parametrize("failure", ["timeout", "expired", "refused", "wrong-action", "wrong-owner"])
def test_denied_or_uncertain_never_writes(desk, member, failure):
    if failure == "timeout":
        member.verify.side_effect = TimeoutError
    elif failure == "expired":
        member.expiry = time.time() - 1
    elif failure == "refused":
        member.granted = False
    else:
        member.verify.side_effect = None
        member.verify.return_value = access.Membership(8 if failure == "wrong-owner" else 7,
                                                       "books" if failure == "wrong-action" else "put", member.expiry)
    resp = upload(desk, DATA, NAME)
    assert resp.status_code == (503 if failure == "timeout" else 403)
    assert not desk.files.files
    assert not desk.db.recoverable()
    assert not desk.q.pending
    if failure == "timeout":
        member.verify.side_effect = lambda uid, op: access.Membership(uid, op, member.expiry)
        assert poll(desk, resp.json()["job_id"]).status_code == 503


def test_uncommitted_actor_with_no_row_stays_unresolved(desk, member, monkeypatch):
    fault = Mock(side_effect=Pending)
    monkeypatch.setattr(desk.db, "register_actor", fault)
    resp = upload(desk, DATA, NAME)
    assert resp.status_code == 503
    job = resp.json()["job_id"]
    fault.assert_called_once()
    assert desk.db.lookup(job) is None
    assert poll(desk, job).status_code == 503
    assert not desk.q.pending


def test_grant_cannot_slide_during_read(desk, member, monkeypatch):
    import publication_access

    desk.service.put(NAME, DATA)
    now = time.time()
    member.expiry = now + 1
    clock = SimpleNamespace(time=lambda: now)
    monkeypatch.setattr(publication_access, "time", clock)
    get = desk.index._get

    def delayed(**kw):
        member.expiry += 120
        clock.time = lambda: now + 2
        return get(**kw)

    monkeypatch.setattr(desk.index, "_get", delayed)
    response = desk.api.get("/library")
    assert member.expiry > now + 100
    assert response.status_code == 403
    assert NAME not in response.text


def test_two_eligible_actors_same_base_only_one_publishes(desk, member, monkeypatch):
    for uid in (7, 8):
        member.uid = uid
        assert upload(desk, DATA + bytes([64 + uid]), NAME).status_code == 202
    requests = desk.db.recoverable()
    assert len(requests) == 2
    assert all(req.base is None for req in requests)
    for _ in range(2):
        run_one(desk, monkeypatch)
    assert sorted(desk.db.status(req) for req in requests) == ["failed", "ready"]
    assert desk.db.snapshot().revision == 1
    assert list(desk.q.acks.values()) == [1, 1]


def test_member_revoked_while_reading_result(desk, member, monkeypatch):
    monkeypatch.setattr(job_queue.cache, "mode", lambda: "off")
    native = desk.db.publish

    def revoke(candidate):
        receipt = native(candidate)
        member.granted = False
        return receipt

    monkeypatch.setattr(desk.db, "publish", revoke)
    resp = upload(desk, DATA, NAME)
    assert resp.status_code == 403
    assert NAME not in resp.text
    assert desk.db.snapshot().revision == 1
    assert not desk.q.pending


def test_delete_admission_loss_cannot_delete_replacement(desk, member, monkeypatch):
    desk.service.put(NAME, DATA)
    register = desk.db.register_actor
    attempts = []

    def interrupt(*args):
        attempts.append(args[1])
        desk.sql.interrupt_once("commit", TimeoutError())
        return register(*args)

    with monkeypatch.context() as mp:
        mp.setattr(desk.db, "register_actor", interrupt)
        response = desk.api.delete("/library", params={"doc_id": NAME}, headers=confirmed(desk.api, NAME))
    assert response.status_code == 503
    job = response.json()["job_id"]
    assert len(attempts) == 1
    assert poll(desk, job).status_code == 503
    desk.service.put(NAME, b"replacement")
    with pytest.raises(Pending):
        member.port.remove(7, job, NAME)
    assert desk.db.snapshot().revision == 2
    assert desk.service.view({NAME}).read(NAME).source == b"replacement"


@pytest.mark.parametrize("name", ["../x.md", "a/b.md", "x.unknown", "x" * 181 + ".md"])
def test_internal_commands_require_normalized_names(desk, member, name):
    with pytest.raises(desk.db.Conflict):
        member.port.upload(7, "input", name, DATA)
    assert not desk.db.recoverable()
    assert not desk.files.files
    assert not desk.q.pending


def test_schema_must_be_confirmed_before_binding(desk, monkeypatch):
    import db

    check = Mock(side_effect=db.TransactionUnavailable)
    monkeypatch.setattr(db, "require_catalog_actors", check)
    with pytest.raises(Pending):
        access.bind_shared_publications(desk.service, verify=Mock())
    check.assert_called_once()
    assert not desk.files.files
    assert not desk.q.pending


def test_accepted_but_notification_not_attempted_is_recoverable(desk, member, monkeypatch):
    commit = desk.db.register_actor
    records = []

    def interrupt(*args):
        records.append(commit(*args))
        raise Pending

    with monkeypatch.context() as mp:
        mp.setattr(desk.db, "register_actor", interrupt)
        response = upload(desk, DATA, NAME)
    job = response.json()["job_id"]
    assert response.status_code == 503
    assert records == [True]
    assert not desk.q.pending
    replacement = access.bind_shared_publications(desk.new(), verify=member.verify)
    assert replacement.status(7, job)["status"] == "queued"
    assert replacement.upload(7, job, NAME, DATA)["status"] == "queued"
    assert not desk.q.pending
    run_one(desk, monkeypatch)
    assert replacement.status(7, job)["status"] == "ready"
    assert desk.db.snapshot().revision == 1
    assert not desk.q.acks


def test_actor_disappearing_in_transaction_cancels_insert(desk, member):
    hits = []

    def revoke(sql):
        if sql.startswith("after INSERT INTO catalog_jobs"):
            hits.append(sql)
            member.granted = False

    desk.sql.boundary = revoke
    response = upload(desk, DATA, NAME)
    assert response.status_code == 403
    assert len(hits) == 1
    assert not desk.db.recoverable()
    assert not desk.q.pending
    assert not desk.index.calls


def test_unavailable_actor_lookup_exposes_no_scope(desk, member):
    reply = upload(desk, DATA, NAME)
    job = reply.json()["job_id"]
    failed = desk.sql.interrupt_once("SELECT actor_user_id", TimeoutError("hidden"))
    response = poll(desk, job)
    assert response.status_code == 503
    failed.assert_called_once()
    assert response.json()["job_id"] == job
    assert NAME not in response.text
    assert "hidden" not in response.text
    assert poll(desk, job).json()["job"]["status"] == "queued"
    assert len(desk.q.pending) == 1
