"""Real catalog transactions with deterministic worker turns and no notification transport."""

from threading import Event
from unittest.mock import Mock

import pytest
from catalog_memory import catalog as catalog
from publication_transport import desk as desk
from publication_transport import shared_thread as shared_thread
from publication_transport import upload

import job_queue
import worker
from job_state import LEASE_SECONDS, Pending

BODY = b"island " * 30


@pytest.fixture
def offline(desk, monkeypatch):
    monkeypatch.setattr(job_queue.cache, "mode", lambda: "off")
    blocked = Mock(side_effect=AssertionError("notification transport while off"))
    monkeypatch.setattr(job_queue.cache, "client", blocked)
    for op in ("recover_notices", "take_notice", "confirm_notice"):
        monkeypatch.setattr(job_queue, op, blocked)
    for op in ("recoverable", "publish"):
        monkeypatch.setattr(desk.db, op, Mock(wraps=getattr(desk.db, op)))
    yield desk
    blocked.assert_not_called()
    assert not desk.q.calls
    assert not desk.q.acks
    assert job_queue.cache.mode() == "off"


def interrupted(d, mp, point, data=BODY):
    native = d.db.register_actor
    seen = []

    def commit(*args):
        if point == "reply":
            d.sql.interrupt_once("committed", TimeoutError())
        assert native(*args) is (point != "reply")
        seen.append(args[1])
        if point == "handoff":
            raise Pending
        return False

    with mp.context() as patch:
        patch.setattr(d.db, "register_actor", commit)
        response = upload(d, data)
    assert response.status_code == (202 if point == "reply" else 503)
    request, = seen
    assert request.job_id == response.json()["job_id"]
    return request


def check_once(d, request, scans):
    assert d.db.recoverable.call_count == scans
    assert d.db.publish.call_count == 1
    assert d.db.lookup(request.job_id).status == "ready"
    assert d.db.snapshot().revision == 1
    assert d.new().view({request.doc_id}).read(request.doc_id).source == BODY
    assert d.index.embed.embed_documents.call_count == 2
    assert len(d.index.rows) == 4


@pytest.mark.parametrize("point", ["reply", "handoff"])
def test_off_boot_recovers_without_polling(offline, monkeypatch, point):
    d = offline
    req = interrupted(d, monkeypatch, point)
    assert d.db.status(req) == "queued"
    assert not d.index.calls
    worker.main(d.new())
    check_once(d, req, 1)
    worker.main(d.new())
    check_once(d, req, 2)


def test_off_scanner_stays_available_after_empty_boot_and_outage(offline, monkeypatch):
    d = offline
    stop = Event()
    scans = d.db.recoverable
    requests = []

    def next_turn(seconds):
        assert seconds > 0
        if scans.call_count == 1:
            requests.append(interrupted(d, monkeypatch, "handoff"))
            scans.side_effect = Pending
        elif scans.call_count == 2:
            assert not d.db.publish.called
            scans.side_effect = None
        else:
            stop.set()
        return stop.is_set()

    monkeypatch.setattr(stop, "wait", next_turn)
    worker.run_catalog(d.new(), stop)
    check_once(d, requests[0], 3)


@pytest.mark.parametrize("scanner_first", [True, False])
def test_sync_and_scanner_share_the_claim(offline, monkeypatch, scanner_first):
    d = offline
    claim = d.db.claim
    gate = []

    def race(req):
        if not gate:
            gate.append(req)
            if not scanner_first:
                owned = claim(req)
            worker.main(d.new())
            if not scanner_first:
                return owned
        return claim(req)

    monkeypatch.setattr(d.db, "claim", race)
    result = upload(d, BODY)
    assert result.status_code == 200
    assert result.json()["job_id"] == gate[0].job_id
    check_once(d, gate[0], 1)


def test_simultaneous_commands_keep_one_head(offline, monkeypatch):
    d = offline
    requests = [interrupted(d, monkeypatch, "handoff", b * 120) for b in (b"A", b"B")]
    worker.main(d.new())
    assert sorted(d.db.status(r) for r in requests) == ["failed", "ready"]
    assert d.db.publish.call_count == d.db.snapshot().revision == d.db.recoverable.call_count == 1
    assert d.index.embed.embed_documents.call_count == 1


def test_live_lease_not_stolen_and_stop_checked_before_next_claim(offline, monkeypatch):
    d = offline
    req = interrupted(d, monkeypatch, "handoff")
    old = d.db.claim(req)
    d.sql.now += LEASE_SECONDS - 1
    worker.main(d.new())
    assert d.db.status(req) == "running"
    assert not d.db.publish.called
    d.sql.now += 1
    stop = Event()

    def closing():
        stop.set()
        return [req]

    d.db.recoverable.side_effect = closing
    worker.run_catalog(d.new(), stop)
    assert d.db.lookup(req.job_id).generation == old.generation
    d.db.recoverable.side_effect = None
    worker.main(d.new())
    assert d.db.lookup(req.job_id).generation != old.generation
    check_once(d, req, 3)
    with pytest.raises(d.db.Conflict):
        d.db.fail(old)
