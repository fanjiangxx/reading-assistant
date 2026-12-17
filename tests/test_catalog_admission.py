"""Exercise actor binding at the SQL and commit boundaries without external services."""

import sqlite3
from unittest.mock import Mock

import pytest
from catalog_memory import Memory, request
from catalog_memory import catalog as catalog
from publication_transport import desk as desk
from publication_transport import run_one, upload
from publication_transport import shared_thread as shared_thread

import db
from job_state import Pending

BODY = b"draft " * 20


def poll(desk, job):
    return desk.api.get("/upload/status", params={"job_id": job})


def test_actor_and_queue_share_the_insert(desk):
    reply = upload(desk, BODY)
    assert reply.status_code == 202
    job = reply.json()["job_id"]
    assert desk.sql.execute("SELECT actor_user_id, status FROM catalog_jobs").fetchall() == [(7, "queued")]
    statements = [q for q in desk.sql.commands if q.startswith("INSERT INTO catalog_jobs")]
    assert len(statements) == 1
    assert "actor_user_id" in statements[0]
    assert desk.db.actor_request(7, job) == desk.db.lookup(job).request
    assert len(desk.q.pending) == 1


def test_existing_schema_requires_explicit_upgrade(catalog):
    ledger, sql = catalog
    raw = sqlite3.connect(":memory:", factory=Memory, isolation_level=None)
    raw.commands = []
    raw.boundary = lambda q: None
    try:
        raw.execute("CREATE TABLE catalog_jobs(job_id TEXT PRIMARY KEY)")
        raw.execute("INSERT INTO catalog_jobs VALUES ('history')")
        with pytest.raises(db.TransactionUnavailable):
            db.require_catalog_actors(raw.cursor())
        db.upgrade_catalog_actors(raw.cursor())
        db.upgrade_catalog_actors(raw.cursor())
        db.require_catalog_actors(raw.cursor())
        assert raw.execute("SELECT job_id, actor_user_id FROM catalog_jobs").fetchall() == [("history", None)]
    finally:
        raw.close()
    with sql.cursor() as cur:
        db.require_catalog_actors(cur)
    assert not any("ALTER TABLE" in s for s in sql.commands)


def test_legacy_jobs_never_acquire_an_actor(desk):
    req = desk.service.submit("internal", "unit.txt", BODY)
    assert poll(desk, req.job_id).status_code == 403
    port = desk.api.app.state.publications
    with pytest.raises(PermissionError):
        port.upload(7, req.job_id, req.doc_id, BODY)
    assert desk.sql.execute("SELECT actor_user_id FROM catalog_jobs").fetchall() == [(None,)]
    assert not desk.q.pending


@pytest.mark.parametrize("when", ["before", "after", "readback"])
def test_unknown_admission_does_not_notify_or_repeat(desk, monkeypatch, when):
    events = []

    def fault(sql):
        if sql.startswith("INSERT INTO catalog_jobs"):
            events.append("insert")
        if events == ["insert"] and sql == ("commit" if when == "before" else "committed"):
            events.append("lost")
            raise TimeoutError
        if events[-1:] == ["lost"] and sql.startswith("SELECT"):
            events.append("new transaction")
            if when == "readback":
                raise TimeoutError

    connections = Mock(wraps=db._pool.connection)
    monkeypatch.setattr(db._pool, "connection", connections)
    desk.sql.boundary = fault
    response = upload(desk, BODY)
    desk.sql.boundary = lambda q: None
    job = response.json()["job_id"]
    assert events == ["insert", "lost", "new transaction"]
    assert not desk.q.pending
    assert not desk.index.calls
    assert desk.db.snapshot().revision == 0
    assert connections.call_count >= 2
    if when != "after":
        assert response.status_code == 503
    if when == "before":
        assert desk.db.lookup(job) is None
        assert poll(desk, job).status_code == 503
        with pytest.raises(Pending):
            desk.api.app.state.publications.upload(7, job, "unit.txt", BODY)
        assert not desk.q.pending
        return
    assert poll(desk, job).json()["job"]["status"] == "queued"
    run_one(desk, monkeypatch)
    assert poll(desk, job).json()["job"]["status"] == "ready"
    assert desk.db.snapshot().revision == 1
    assert desk.index.embed.embed_documents.call_count == 1


def test_actor_checked_inside_insert_and_after_lost_reply(catalog):
    ledger, sql = catalog
    req = request(ledger)
    actor = 7

    def refuse():
        assert sql.in_transaction
        raise PermissionError

    with pytest.raises(PermissionError):
        ledger.register_actor(actor, req, refuse)
    assert ledger.lookup(req.job_id) is None
    with pytest.raises(PermissionError):
        ledger.register_actor(900, req, lambda: True)
    assert ledger.lookup(req.job_id) is None
    assert ledger.register_actor(actor, req, lambda: True)
    assert not ledger.register_actor(actor, req, lambda: True)
    with pytest.raises(PermissionError):
        ledger.register_actor(8, req, lambda: True)
    with pytest.raises(ledger.Conflict):
        ledger.register_actor(actor, request(ledger, base="a" * 32), lambda: True)
    assert ledger.actor_request(actor, req.job_id) == req


def test_eligibility_revoked_before_registration(desk, monkeypatch):
    original = desk.service.objects.store_input

    def revoke(req, data):
        original(req, data)
        desk.sql.execute("UPDATE users SET id=99 WHERE id=7")

    monkeypatch.setattr(desk.service.objects, "store_input", revoke)
    assert upload(desk, BODY).status_code == 403
    assert not desk.q.pending
    assert not desk.db.recoverable()
    assert desk.db.snapshot().revision == 0


def test_notification_reply_loss_keeps_original_owner(desk, monkeypatch):
    desk.q.lost = True
    reply = upload(desk, BODY)
    assert reply.status_code == 503
    job = reply.json()["job_id"]
    assert desk.db.actor_request(7, job).doc_id == "unit.txt"
    assert poll(desk, job).json()["job"]["status"] == "queued"
    original, = desk.q.pending
    run_one(desk, monkeypatch)
    assert desk.q.acks[original] == 1
    assert poll(desk, job).json()["job"]["status"] == "ready"
    assert desk.db.snapshot().revision == 1


@pytest.mark.parametrize("result", [False, None, 1])
def test_transaction_requires_positive_authority(catalog, result):
    ledger, sql = catalog
    with pytest.raises(PermissionError):
        ledger.register_actor(7, request(ledger), lambda: result)
    assert not ledger.recoverable()


def test_maintenance_cannot_adopt_http_registration(desk):
    job = upload(desk, BODY).json()["job_id"]
    req = desk.db.actor_request(7, job)
    with pytest.raises(desk.db.Conflict):
        desk.db.register(req)
    with pytest.raises(desk.db.Conflict):
        desk.service.submit(job, req.doc_id, BODY)
    assert desk.db.actor_request(7, job) == req
    assert len(desk.q.pending) == 1
