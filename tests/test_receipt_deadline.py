"""A reply can expire before receipt or before the publisher has finished handling it."""

from datetime import datetime
from threading import Event
from unittest.mock import Mock

import httpx
import pytest
from catalog_memory import catalog as catalog
from publication_commands import command, confirmed
from publication_transport import desk as desk
from publication_transport import shared_thread as shared_thread
from test_publisher_lifespan import authenticated as authenticated
from test_publisher_lifespan import channel, headers, send, status
from test_publisher_lifespan import offline as offline

import auth
import catalog_reader
import publication_access
import publication_port


class Clock:
    now = 100

    def time(self):
        return self.now


@pytest.fixture
def clock(monkeypatch):
    clock = Clock()

    class TestDate(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls.fromtimestamp(clock.now, tz=tz)

    monkeypatch.setattr(auth.jwt.api_jwt, "datetime", TestDate)
    for module in (publication_port, publication_access, catalog_reader):
        monkeypatch.setattr(module, "time", clock)
    return clock


def pending(response):
    assert response.status_code == 503
    assert response.headers["Retry-After"] == "2"
    assert response.json()["ok"] is False
    assert response.json()["retryable"] is True
    assert set(response.json()) == {"ok", "job_id", "error", "retryable"}
    return response.json()["job_id"]


def denied(response):
    assert response.status_code == 403
    assert set(response.json()) == {"ok", "error"}
    assert "unit.txt" not in response.text


@pytest.fixture
def queued(authenticated, monkeypatch):
    d = authenticated
    move, ack = d.q.blmove, d.q.lrem
    permit, confirmed = Event(), Event()

    def first(*args, **kw):
        if permit.wait(0.05):
            permit.clear()
            return move(*args, **kw)
        return None

    def last(*args):
        result = ack(*args)
        confirmed.set()
        return result

    monkeypatch.setattr(d.q, "blmove", first)
    monkeypatch.setattr(d.q, "lrem", last)
    monkeypatch.setattr(d.db, "register_actor", Mock(wraps=d.db.register_actor))
    return d, permit, confirmed


@pytest.mark.parametrize(("arrival", "expiry"), [(129, 200), (130, 200), (131, 200), (119, 119), (130, 130)])
def test_queued_reply_at_deadline(queued, clock, monkeypatch, arrival, expiry):
    d, permit, confirmed = queued
    original = httpx.MockTransport.handle_request
    receipts = []

    def arrive(self, request):
        reply = original(self, request)
        if not receipts:
            receipts.append((reply.status_code, reply.json()["status"]))
            clock.now = arrival
        return reply

    monkeypatch.setattr(httpx.MockTransport, "handle_request", arrive)
    with channel(d, monkeypatch) as case:
        case.api.headers.update(headers(exp=expiry))
        result = send(case.api)
        assert receipts == [(200, "queued")]
        assert len(case.calls) == d.db.register_actor.call_count == len(d.q.pending) == 1
        assert case.calls[0]["expires_at"] == min(expiry, 130)
        assert d.db.snapshot().revision == d.db.publish.call_count == 0
        permit.set()
        assert confirmed.wait(5)
        assert d.db.publish.call_count == d.db.snapshot().revision == sum(d.q.acks.values()) == 1
        if expiry <= arrival:
            denied(result)
            assert case.api.get("/library").status_code == 401
            return
        if arrival == 129:
            assert result.status_code == 202
            assert "Retry-After" not in result.headers
            job = result.json()["job_id"]
        else:
            job = pending(result)
        assert status(case.api, job).json()["job"]["status"] == "ready"
        assert status(case.api, job, 8).status_code == 403
        assert [c["action"] for c in case.calls] == ["put", "status", "status"]
        assert d.db.publish.call_count == d.db.register_actor.call_count == 1


@pytest.mark.parametrize("reason", ["deadline", "revoke", "both", "account"])
def test_admitted_before_notification(queued, clock, monkeypatch, reason):
    d, _, _ = queued
    register = d.db.register_actor

    def admitted(*args):
        fresh = register(*args)
        clock.now = 120 if reason in {"revoke", "account"} else 130
        if reason in {"revoke", "both"}:
            case.deny.update({(7, "put"), (7, "status")})
        return fresh

    with channel(d, monkeypatch) as case:
        monkeypatch.setattr(d.db, "register_actor", admitted)
        case.api.headers.update(headers(exp=120 if reason == "account" else 200))
        result = send(case.api)
        assert len(case.calls) == register.call_count == 1
        assert not d.q.pending
        assert not d.db.publish.called
    finished = Event()
    publish = d.db.publish

    def published(*args):
        receipt = publish(*args)
        finished.set()
        return receipt

    monkeypatch.setattr(d.db, "publish", published)
    with channel(d, monkeypatch) as restored:
        assert finished.wait(5)
        assert publish.call_count == d.db.snapshot().revision == 1
        assert not restored.calls
        assert not d.q.acks
        if reason != "deadline":
            denied(result)
            return
        job = pending(result)
        restored.deny.add((7, "status"))
        assert status(restored.api, job).status_code == 403
        restored.deny.clear()
        assert status(restored.api, job).json()["job"]["status"] == "ready"
        assert register.call_count == publish.call_count == 1


@pytest.mark.parametrize("where", ["before", "received", "policy"])
def test_not_admitted(queued, clock, monkeypatch, where):
    d, _, _ = queued
    with channel(d, monkeypatch) as case:
        case.api.headers.update(headers(exp=200))
        if where == "before":
            send_cmd = publication_port._send

            def before(*args, **kw):
                clock.now = 130
                return send_cmd(*args, **kw)

            monkeypatch.setattr(publication_port, "_send", before)
        elif where == "received":
            original = httpx.MockTransport.handle_request

            def arrive(self, request):
                clock.now = 130
                return original(self, request)

            monkeypatch.setattr(httpx.MockTransport, "handle_request", arrive)
        else:
            case.deny.add((7, "put"))
        denied(send(case.api))
        assert len(case.calls) == int(where != "before")
        assert not d.db.register_actor.called
        assert not d.db.publish.called
        assert not d.q.pending
        assert not d.files.files


def test_delete_reply_lost_and_conflicting_payload(offline, clock, monkeypatch):
    with channel(offline, monkeypatch) as case:
        case.api.headers.update(headers(exp=200))
        key = command()
        result = send(case.api, fields=key)
        assert result.status_code == 200
        first = result.json()["job_id"]
        assert send(case.api, b"changed", fields=key).status_code == 409
        assert [call["job_id"] for call in case.calls] == [first, first]
        deletion = confirmed(case.api, "unit.txt")
        assert offline.db.snapshot().revision == 1
        case.fail = "after"
        original = pending(case.api.delete("/library?doc_id=unit.txt", headers=deletion))
        case.fail = ""
        assert status(case.api, original).json()["job"]["status"] == "deleted"
        assert [c["action"] for c in case.calls] == ["put", "put", "books", "delete", "status"]
        assert offline.db.snapshot().revision == offline.db.publish.call_count == 2
