"""Real public routes with a synthetic ledger and no external transport."""

import json
import ssl
from unittest.mock import Mock

import httpcore
import httpx
import pytest
from catalog_memory import catalog as catalog
from fastapi.testclient import TestClient
from publication_commands import command, confirmed
from publication_sample import published_library
from publication_transport import desk as desk
from publication_transport import shared_thread as shared_thread
from test_publication_access import authenticated as bare_api
from test_publication_access import status as bare_status
from test_publisher_lifespan import authenticated as authenticated
from test_publisher_lifespan import channel, headers, send, status
from test_publisher_lifespan import offline as offline
from test_receipt_deadline import clock as clock
from test_receipt_deadline import denied, pending

import job_queue
import main
import publication_port
from routers import library


def submit(api, action, *, deletion=None):
    if action == "put":
        return send(api)
    fields = command() if deletion is None else deletion
    if action == "delete":
        return api.delete("/library", params={"doc_id": "unit.txt"}, headers=fields)
    return api.post("/library/delete", params={"doc_id": "unit.txt"}, headers=fields)


@pytest.fixture
def previous_confirmation(action):
    if action == "put":
        return None
    with published_library() as (_, source, _patch):
        assert send(source.api).status_code == 200
        return confirmed(source.api, "unit.txt")


def unsent(response, action):
    assert response.status_code == 503
    assert response.headers["Cache-Control"] == "no-store"
    assert "Retry-After" not in response.headers
    payload = response.json()
    assert set(payload) == {"ok", "sent", "error"}
    assert payload["ok"] is payload["sent"] is False
    assert "未送出" in payload["error"]
    assert ("上传" if action == "put" else "删除") in payload["error"]


def record(label, response):
    item = dict(case=label, status=response.status_code, body=response.json())
    item["headers"] = {
        k: response.headers[k] for k in ("Retry-After", "Cache-Control") if k in response.headers
    }
    print("PUBLIC", json.dumps(item, ensure_ascii=False))


@pytest.mark.parametrize("assembly", ["absent", "none", "writer"])
def test_reject_unbound_writes_without_fallback(desk, monkeypatch, assembly):
    bare_api(desk, monkeypatch)
    if assembly != "absent":
        desk.api.app.state.publications = desk.service if assembly == "writer" else None
    forbidden = Mock(side_effect=AssertionError("legacy fallback"))
    monkeypatch.setattr(job_queue, "get_job", forbidden)
    monkeypatch.setattr(library.UploadStage, "create", forbidden)
    monkeypatch.setattr(library.cache, "get_json", forbidden)
    monkeypatch.setattr(library, "remove_document", forbidden)
    unsent(send(desk.api), "put")
    assert pending(bare_status(desk, "known")) == "known"
    assert desk.api.get("/library").status_code == 503
    unsent(submit(desk.api, "delete"), "delete")
    forbidden.assert_not_called()
    assert not desk.files.files
    assert not desk.q.pending
    assert not desk.index.calls


@pytest.mark.parametrize("action", ["put", "delete", "post-delete"])
def test_absent_channel_and_recovery(offline, monkeypatch, action):
    d = offline
    register = Mock(wraps=d.db.register_actor)
    monkeypatch.setattr(d.db, "register_actor", register)
    with monkeypatch.context() as unconfigured, TestClient(main.app, headers=headers()) as api:
        transmit = Mock(side_effect=AssertionError("unconfigured transport"))
        unconfigured.setattr(httpx.HTTPTransport, "handle_request", transmit)
        response = submit(api, action)
        record("disabled-" + action, response)
        unsent(response, action)
        transmit.assert_not_called()
    assert register.call_count == d.db.publish.call_count == d.db.snapshot().revision == 0
    assert not d.files.files
    with channel(d, monkeypatch) as restored:
        assert not restored.calls
        assert not restored.api.get("/library").json()["books"]
        assert register.call_count == d.db.snapshot().revision == 0
        uploaded = send(restored.api)
        assert uploaded.status_code == 200
        job = uploaded.json()["job_id"]
        if action != "put":
            deletion = confirmed(restored.api, "unit.txt")
            deleted = submit(restored.api, action, deletion=deletion)
            assert deleted.status_code == 200
            job = deleted.json()["job_id"]
        expected = ["books", "put"] + ([] if action == "put" else ["books", "delete"])
        assert [c["action"] for c in restored.calls] == expected
    count = 1 if action == "put" else 2
    with TestClient(main.app, headers=headers()) as api:
        query = status(api, job)
        record("disabled-status", query)
        assert pending(query) == job
        assert "导入" not in query.text
        assert "上传" not in query.text
    with channel(d, monkeypatch) as restored:
        assert status(restored.api, job, 8).status_code == 403
        check = status(restored.api, job)
        record("restored-" + action, check)
        assert check.json()["job"]["status"] == ("ready" if action == "put" else "deleted")
        assert [c["action"] for c in restored.calls] == ["status", "status"]
    assert register.call_count == d.db.publish.call_count == d.db.snapshot().revision == count


@pytest.mark.parametrize("action", ["put", "delete"])
@pytest.mark.parametrize(("phase", "end"), [("connect", 100), ("tls", 130), ("connect", 200), ("headers", 100)])
def test_transport_boundary(previous_confirmation, offline, clock, monkeypatch, action, phase, end):
    endpoint = publication_port.Endpoint(offline.files.root / "channel", ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT))
    monkeypatch.setattr(main.app.state, "publication_endpoint", endpoint, raising=False)

    def fail(*args, **kwargs):
        clock.now = end
        raise httpcore.ConnectTimeout("not public")

    stream = Mock()
    stream.get_extra_info.return_value = None
    stream.write.side_effect = fail
    stream.start_tls.return_value = stream
    if phase == "tls":
        stream.start_tls.side_effect = fail
    connect = Mock(return_value=stream, side_effect=fail if phase == "connect" else None)
    monkeypatch.setattr(httpcore.SyncBackend, "connect_unix_socket", connect)
    with TestClient(main.app, headers=headers(exp=200)) as api:
        response = submit(api, action, deletion=previous_confirmation)
        record(phase + "-" + action, response)
        connect.assert_called_once()
        assert "not public" not in response.text
        assert stream.start_tls.call_count == int(phase != "connect")
        assert stream.write.call_count == int(phase == "headers")
        if end == 200:
            denied(response)
        elif phase == "headers":
            assert pending(response)
        else:
            unsent(response, action)
        assert pending(status(api, "known")) == "known"
    assert offline.db.publish.call_count == offline.db.snapshot().revision == 0


@pytest.mark.parametrize("action", ["put", "delete"])
@pytest.mark.parametrize("arrived", [False, True])
def test_same_exception_on_opaque_transport_does_not_prove_non_delivery(
    offline, monkeypatch, action, arrived
):
    d = offline
    with channel(d, monkeypatch) as case:
        base = int(action == "delete")
        deletion = None
        if base:
            assert send(case.api).status_code == 200
            deletion = confirmed(case.api, "unit.txt")
        setup = ["put", "books"] if base else []
        assert [c["action"] for c in case.calls] == setup
        register = Mock(wraps=d.db.register_actor)
        original = httpx.MockTransport.handle_request
        received = Mock(wraps=case.private.post)

        def interrupted(transport, req):
            if arrived:
                original(transport, req)
            raise httpx.ConnectTimeout("not public")

        with monkeypatch.context() as fault:
            fault.setattr(d.db, "register_actor", register)
            fault.setattr(case.private, "post", received)
            fault.setattr(httpx.MockTransport, "handle_request", interrupted)
            response = submit(case.api, action, deletion=deletion)
        record("unknown-" + action + "-" + str(arrived), response)
        job = pending(response)
        assert "not public" not in response.text
        if action == "delete":
            assert "删除" in response.text
            assert "导入" not in response.text
            assert "上传" not in response.text
            assert "已删除" not in response.text
        assert register.call_count == received.call_count == int(arrived)
        before = d.db.snapshot().revision
        assert before == d.db.publish.call_count == base + int(arrived)
        result = status(case.api, job)
        if arrived:
            assert case.calls[len(setup)]["job_id"] == job
            assert result.json()["job"]["status"] == ("ready" if base == 0 else "deleted")
        else:
            assert pending(result) == job
        assert [c["action"] for c in case.calls] == setup + [action] * int(arrived) + ["status"]
        assert before == d.db.publish.call_count == d.db.snapshot().revision
