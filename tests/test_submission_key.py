"""Public and private write boundaries. A missing intent must never create one."""

import pytest
from catalog_memory import catalog as catalog
from fastapi.testclient import TestClient
from publication_transport import desk as desk
from publication_transport import shared_thread as shared_thread
from test_document_version import OTHER, VERSION, confirmed, put, sample, source
from test_publication_intent import DATA, NAME, counts, intent, lookup, prepare, remove
from test_publisher_lifespan import authenticated as authenticated
from test_publisher_lifespan import channel, headers, status
from test_publisher_lifespan import offline as offline
from test_receipt_deadline import pending

import main
from doc_catalog import Conflict
from publication_port import Command


def rejected(response, code=409):
    assert response.status_code == code
    assert set(response.json()) == {"ok", "error"}
    assert "Retry-After" not in response.headers
    assert "X-FinRAG-Account-Changed" not in response.headers


@pytest.mark.parametrize("count", [2, 3])
def test_unkeyed_never_reaches_writer(offline, monkeypatch, count):
    with channel(offline, monkeypatch) as c:
        packet = prepare({})
        replies = [c.api.post("/upload", **packet) for _ in range(2)]
        if count == 3:
            replies.append(put(c.api, {}, OTHER))
        print("KEYLESS", count, [r.status_code for r in replies], counts(offline, c))
        sample("legacy", replies[-1])
        assert counts(offline, c) == (0, 0, 0, 0, 0, 0)
        for reply in replies:
            rejected(reply)
            assert "确认" in reply.json()["error"]
        assert not offline.files.files


def test_unconfirmed_overwrite_and_malformed_key(offline, monkeypatch):
    with channel(offline, monkeypatch) as c:
        assert put(c.api, intent()).status_code == 200
        token = confirmed(c.api)[VERSION]
        for fields in ({}, {VERSION: token}, intent()):
            rejected(put(c.api, fields, OTHER))
        for key in ("", "bad", "00000000-0000-0000-0000-000000000000"):
            fields = {"Idempotency-Key": key, VERSION: token}
            rejected(put(c.api, fields), 400)
            rejected(remove(c.api, fields), 400)
        assert source(offline) == DATA
        assert counts(offline, c)[1:] == (1, 1, 1, 1, 0)


@pytest.mark.parametrize("action", ["put", "delete"])
@pytest.mark.parametrize("job", ["job-historical", "op-abc"])
def test_legacy_channel_cannot_invent_intent(monkeypatch, action, job):
    monkeypatch.setattr("publication_port.time", type("Clock", (), {"time": lambda: 100}))
    cmd = Command(uid=7, expires_at=125, job_id=job, action=action, name=NAME, expected="f" * 64)
    with pytest.raises(Conflict):
        cmd.check()


def test_first_delete_replay_new_confirmation_and_known_absence(offline, monkeypatch):
    with channel(offline, monkeypatch) as c:
        assert put(c.api, intent()).status_code == 200
        erase = confirmed(c.api)
        missing = sample("never-registered", remove(c.api, erase, name="other.txt"))
        rejected(missing, 404)
        removed = sample("removed", remove(c.api, erase))
        assert removed.status_code == 200
        repeat = sample("repeated", remove(c.api, erase, method="DELETE"))
        assert repeat.json() == removed.json()
        stale = sample("old-confirmation", remove(c.api, {**erase, **intent()}))
        rejected(stale)
        assert counts(offline, c)[1:] == (2, 2, 2, 2, 0)
        assert put(c.api, intent(), OTHER).status_code == 200
        assert remove(c.api, erase).json() == removed.json()
        assert not lookup(c.api, erase).json()["job"]["current"]
        assert source(offline) == OTHER
        assert counts(offline, c)[1:] == (3, 3, 3, 3, 0)


def test_query_only_and_identity(offline, monkeypatch):
    key = intent()
    with TestClient(main.app, headers=headers()) as api:
        unsent = sample("unbound", put(api, key))
        assert unsent.status_code == 503
        assert unsent.json()["sent"] is False
        assert "job_id" not in unsent.json()
    with channel(offline, monkeypatch) as c:
        api = c.api
        assert put(api, {**key, **headers(exp=1)}).status_code == 401
        c.deny.add((7, "put"))
        rejected(put(api, key), 403)
        c.deny.clear()
        c.fail = "after"
        job = pending(sample("lost", put(api, key)))
        c.fail = ""
        rejected(status(api, job, 8), 403)
        assert lookup(api, key).json()["job"]["job_id"] == job
        assert sample("found", status(api, job)).json()["job"]["status"] == "ready"
        assert counts(offline, c)[1:] == (1, 1, 1, 1, 0)
