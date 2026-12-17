"""Reconcile by original actor and intent with real ledger operations on an isolated medium."""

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
from test_published_pages import NAME, body, contents, directory, read, submit
from test_publisher_lifespan import authenticated as authenticated
from test_publisher_lifespan import channel
from test_publisher_lifespan import offline as offline

import reindex
from doc_catalog import Conflict
from job_state import Pending
from legacy_import import Approval
from legacy_recovery import Unconfirmed, reconcile
from publication_access import Membership


@pytest.fixture
def transfer_input(offline, monkeypatch):
    key = intent()
    data = body()
    approved = Approval(7, NAME, sha256(data).hexdigest(), len(data), key["Idempotency-Key"])
    services = []
    op = reindex.open_publications

    def factory(**opts):
        services.append(op(**opts))
        return services[-1]

    def member(actor, action):
        return Membership(actor, action, time.time() + 60)

    def check(record=approved, verify=member, actor=7, payload=data, resolve=None):
        return reconcile(services[-1], actor, payload, 1, approved=resolve or {1: record}.get, verify=verify)

    monkeypatch.setattr(reindex, "open_publications", factory)
    return check, key, approved


@pytest.mark.parametrize("phase", ["staged", "registered", "committed"])
def test_receipt_loss_then_restart(offline, monkeypatch, transfer_input, phase):
    check, key, _ = transfer_input
    register = offline.db.register_actor

    def interrupt(*args):
        if phase == "staged":
            raise Pending
        assert register(*args)
        raise Pending

    with channel(offline, monkeypatch) as c:
        with monkeypatch.context() as mp:
            if phase == "committed":
                c.fail = "after"
            else:
                mp.setattr(offline.db, "register_actor", interrupt)
            r = c.api.post("/upload", **prepare(key, NAME, body()))
            assert r.status_code == 503
            assert "sent" not in r.json()
            job = r.json()["job_id"]
        frozen = offline.files.files.copy()
        if phase == "staged":
            assert len(frozen) == 1
            assert offline.db.lookup(job) is None
            assert counts(offline, c) == (1, 0, 0, 0, 0, 0)
        else:
            receipt = check()
            assert receipt.outcome == ("queued" if phase == "registered" else "ready")
            assert receipt.job_id == job
            assert counts(offline, c)[:2] == (1, 1)
        print("WIRE", phase, r.status_code, counts(offline, c))
    ready = Event()
    publish = offline.db.publish

    def finish(*args):
        result = publish(*args)
        ready.set()
        return result

    with monkeypatch.context() as mp:
        if phase == "registered":
            mp.setattr(offline.db, "publish", finish)
        with channel(offline, mp) as restored:
            if phase == "registered":
                assert ready.wait(5)
            for _ in range(2):
                if phase == "staged":
                    with pytest.raises(Unconfirmed) as exc:
                        check()
                    assert exc.value.held
                    assert lookup(restored.api, key).status_code == 503
                    assert offline.files.files == frozen
                    assert offline.db.lookup(job) is None
                else:
                    result = check()
                    assert result.job_id == job
                    assert result.current
                    assert result.outcome == "ready"
                    assert contents(read(restored.api)) == body()
                    assert lookup(restored.api, key).json()["job"]["job_id"] == job
            assert not any(m["action"] != "books" and m["action"] != "status" for m in restored.calls)
            assert publish.call_count == offline.db.snapshot().revision == int(phase != "staged")
            print("RESTART", phase, publish.call_count, offline.db.snapshot().revision)


def test_absence_and_unknown_database_do_not_prove_non_delivery(offline, monkeypatch, transfer_input):
    check, _, _ = transfer_input
    with channel(offline, monkeypatch) as c:
        with pytest.raises(Unconfirmed) as exc:
            check()
        assert not exc.value.held
        with monkeypatch.context() as mp:
            mp.setattr(offline.db, "actor_request", Mock(side_effect=TimeoutError))
            with pytest.raises(Pending) as unavailable:
                check()
            assert not isinstance(unavailable.value, Unconfirmed)
        assert counts(offline, c) == (0, 0, 0, 0, 0, 0)


def test_reconcile_never_revives_old_version(offline, monkeypatch, transfer_input):
    check, key, record = transfer_input
    with channel(offline, monkeypatch) as c:
        reply = c.api.post("/upload", **prepare(key, NAME, body()))
        assert reply.status_code == 200
        job = reply.json()["job_id"]
        assert check().current
        with pytest.raises(PermissionError):
            check(actor=8, record=replace(record, owner=8))
        with pytest.raises(Conflict):
            check(record=replace(record, key=""))
        for action in ("put", "books", "status"):
            def expired(uid, scope, restricted=action):
                return Membership(uid, scope, 0 if scope == restricted else time.time() + 60)

            with pytest.raises(PermissionError):
                check(verify=expired)
        assert remove(c.api, {**intent(), VERSION: directory(c.api)[NAME]}, NAME).status_code == 200
        assert not check().current
        submit(c.api, body(number=2))
        prior = check()
        assert prior.job_id == job
        assert prior.outcome == "ready"
        assert not prior.current
        assert contents(read(c.api)) == body(number=2)
        assert counts(offline, c)[1:] == (3, 3, 3, 3, 0)


def test_changed_approval_during_read_is_not_an_equivalent_job(offline, monkeypatch, transfer_input):
    check, key, record = transfer_input
    with channel(offline, monkeypatch) as c:
        assert c.api.post("/upload", **prepare(key, NAME, body())).status_code == 200
        replacement = replace(record, key=intent()["Idempotency-Key"])
        resolve = Mock(side_effect=[record, replacement, replacement, record])
        with pytest.raises(PermissionError):
            check(resolve=resolve)
        assert counts(offline, c) == (1, 1, 1, 1, 1, 0)
