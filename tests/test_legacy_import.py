"""An unchanged legacy source, a separately provisioned target and one normal write."""

import time
from dataclasses import replace
from hashlib import sha256
from threading import Event
from unittest.mock import Mock

import pytest
from catalog_memory import catalog as catalog
from publication_transport import desk as desk
from publication_transport import shared_thread as shared_thread
from test_document_version import VERSION
from test_publication_intent import counts, intent, lookup, prepare, remove
from test_published_pages import NAME, SIDE, body, contents, directory, read, submit
from test_publisher_lifespan import authenticated as authenticated
from test_publisher_lifespan import channel
from test_publisher_lifespan import offline as offline

import ingest_pdf
import reindex
from doc_catalog import Conflict
from job_state import Pending
from legacy_import import Approval, inspect_import
from publication_access import Membership
from published_book import LegacyLibrary


@pytest.fixture
def source(offline, monkeypatch):
    original = body()
    key = intent()
    record = Approval(7, NAME, sha256(original).hexdigest(), len(original), key["Idempotency-Key"])
    registry = {1: record}
    services = []
    factory = reindex.open_publications

    def capture(**options):
        service = factory(**options)
        services.append(service)
        return service

    monkeypatch.setattr(reindex, "open_publications", capture)

    def inspect(*, uid=7, payload=original, recover=False, verify=None, resolve=None):
        def member(actor, action):
            return Membership(actor, action, time.time() + 60)

        return inspect_import(services[-1], uid, payload, 1, verify=verify or member,
                              approved=resolve or registry.get, recovery=recover)

    yield inspect, key, registry, original
    assert original == body()


def test_legacy_gate_and_separate_target(offline, monkeypatch, source):
    inspect, key, _, data = source
    with channel(offline, monkeypatch) as c:
        with monkeypatch.context() as mp:
            mp.setattr(ingest_pdf, "list_data_files", lambda: [offline.files.root / NAME])
            with pytest.raises(LegacyLibrary):
                inspect()
            assert c.api.get("/library?versions=1").status_code == 503
            reply = c.api.post("/upload", **prepare(intent(), SIDE, body(SIDE)))
            assert reply.status_code == 503
            assert "迁移" in reply.json()["error"]
            assert counts(offline, c)[1:] == (0, 0, 0, 0, 0)
        assert inspect().outcome == "new"
        assert not offline.files.files
        assert c.api.post("/upload", **prepare(key, NAME, data)).status_code == 200
        assert contents(read(c.api)) == data
        report = inspect(recover=True)
        assert report.outcome == "ready"
        assert report.current
        assert report.job_id == lookup(c.api, key).json()["job"]["job_id"]
        assert counts(offline, c)[1:] == (1, 1, 1, 1, 0)


def test_reject_unproved_or_stale_source(offline, monkeypatch, source):
    inspect, _, registry, data = source
    with channel(offline, monkeypatch) as c:
        record = registry[1]
        with pytest.raises(Pending):
            inspect(recover=True)
        for invalid in (None, replace(record, owner=9), replace(record, owner=True)):
            registry[1] = invalid
            with pytest.raises(PermissionError):
                inspect()
        registry[1] = record
        with pytest.raises(PermissionError):
            inspect(verify=lambda uid, action: Membership(uid, action, 0))
        with pytest.raises(PermissionError):
            inspect(resolve=Mock(side_effect=[record, None]))
        for wrong in (data[:-1], body(number=2)):
            with pytest.raises(Conflict):
                inspect(payload=wrong)
        for bad in (replace(record, name="../bad.txt"), replace(record, key=""), replace(record, size=True)):
            registry[1] = bad
            with pytest.raises(Conflict):
                inspect()
        assert not offline.files.files
        assert counts(offline, c) == (0, 0, 0, 0, 0, 0)


def test_no_takeover_between_preview_and_post(offline, monkeypatch, source):
    inspect, key, _, data = source
    with channel(offline, monkeypatch) as c:
        assert inspect().outcome == "new"
        submit(c.api, body(number=2))
        with pytest.raises(Conflict):
            inspect()
        assert c.api.post("/upload", **prepare(key, NAME, data)).status_code == 409
        assert contents(read(c.api)) == body(number=2)
        assert counts(offline, c)[1:] == (1, 1, 1, 1, 0)


def test_reconcile_after_handoff_loss_without_resend(offline, monkeypatch, source):
    inspect, key, registry, data = source
    register = offline.db.register_actor

    def interrupt(*args):
        assert register(*args)
        raise Pending

    with channel(offline, monkeypatch) as c, monkeypatch.context() as mp:
        mp.setattr(offline.db, "register_actor", interrupt)
        assert inspect().outcome == "new"
        response = c.api.post("/upload", **prepare(key, NAME, data))
        assert response.status_code == 503
        assert offline.db.lookup(response.json()["job_id"]).status == "queued"
        assert counts(offline, c) == (1, 1, 0, 0, 0, 0)
    committed = Event()
    publish = offline.db.publish

    def finish(*args):
        receipt = publish(*args)
        committed.set()
        return receipt

    monkeypatch.setattr(offline.db, "publish", finish)
    with channel(offline, monkeypatch) as restored:
        assert committed.wait(5)
        result = inspect(recover=True)
        assert result.outcome == "ready"
        assert result.current
        assert result.job_id == response.json()["job_id"]
        assert not restored.calls
        assert publish.call_count == 1
        assert contents(read(restored.api)) == data
        assert offline.db.snapshot().revision == 1
        with pytest.raises(PermissionError):
            inspect(uid=8, recover=True)
        assert remove(restored.api, {**intent(), VERSION: directory(restored.api)[NAME]}, NAME).status_code == 200
        assert not inspect(recover=True).current
        registry[1] = replace(registry[1], key=intent()["Idempotency-Key"])
        with pytest.raises(Conflict):
            inspect()
        assert not directory(restored.api)
        assert publish.call_count == 2


def test_approval_cannot_relabel_an_existing_job(offline, monkeypatch, source):
    inspect, key, registry, data = source
    with channel(offline, monkeypatch) as c:
        reply = c.api.post("/upload", **prepare(key, NAME, data))
        assert reply.status_code == 200
        original = registry[1]
        registry[1] = replace(original, owner=8)
        with pytest.raises(PermissionError):
            inspect(uid=8, recover=True)
        registry[1] = replace(original, name=SIDE)
        with pytest.raises(Conflict):
            inspect(recover=True)
        other = body(number=2)
        registry[1] = replace(original, sha256=sha256(other).hexdigest(), size=len(other))
        with pytest.raises(Conflict):
            inspect(recover=True, payload=other)
        assert counts(offline, c) == (1, 1, 1, 1, 1, 0)
