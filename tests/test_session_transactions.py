"""Real session routes, synthetic operations and independent SQL connections."""

from concurrent.futures import ThreadPoolExecutor

import pytest

import session_store as store
from tests.session_medium import medium as medium

SID = "s2-7-trial"


def request(m, action, sid=SID, doc="A", title="改题", actor=7):
    headers = {"actor": str(actor)}
    if action == "list":
        return m.client.get("/sessions", params={"doc_id": doc}, headers=headers)
    if action == "new":
        return m.client.post("/sessions/new", params={"doc_id": doc}, headers=headers)
    if action == "rename":
        return m.client.post(
            "/sessions/rename",
            json={"session_id": sid, "title": title},
            headers=headers,
        )
    params = {"session_id": sid, "doc_id": doc}
    if action == "read":
        return m.client.get("/sessions/messages", params=params, headers=headers)
    path = "/session/clear" if action == "clear" else "/sessions/delete"
    return m.client.post(path, params=params, headers=headers)


def failed(response, status):
    payload = response.json()
    assert payload.get("ok") is False, payload
    assert payload["status"] == status
    assert payload["error"]
    assert response.status_code == (404 if status == "missing" else 503)
    assert not {"sessions", "messages"} & payload.keys()


@pytest.mark.parametrize("action", ["list", "new", "read", "rename", "delete", "clear"])
@pytest.mark.parametrize("mode", ["mysql", "auto"])
def test_outage_is_not_an_empty_success(medium, monkeypatch, mode, action):
    m = medium
    m.seed(SID)
    monkeypatch.setenv("FINRAG_DB", mode)
    m.offline = True
    failed(request(m, action), "unavailable")
    assert m.rows(SID) == [("user", "初题")]
    assert m.header(SID) == ("A", "初题")
    assert not store._sessions


@pytest.mark.parametrize("action", ["delete", "clear"])
def test_second_delete_failure_rolls_back_first(medium, action):
    m = medium
    m.seed(SID)
    m.fail = "DELETE FROM session_meta"
    result = request(m, action)
    assert m.rows(SID) == [("user", "初题")]
    assert m.header(SID) == ("A", "初题")
    assert len(m.connections) == 1
    assert not m.commits
    failed(result, "failed")


@pytest.mark.parametrize("action", ["new", "rename", "delete", "clear"])
@pytest.mark.parametrize("loss", ["before", "after"])
def test_commit_receipt_cannot_be_guessed(medium, action, loss):
    m = medium
    if action != "new":
        m.seed(SID)
    m.lose = loss
    result = request(m, action)
    failed(result, "unconfirmed")
    assert m.commits == [(0, loss)]
    assert len(m.connections) == 1
    if action == "new":
        assert m.reader.execute("SELECT COUNT(*) FROM session_meta").fetchone()[
            0
        ] == int(loss == "after")
    elif action == "rename":
        assert m.header(SID) == ("A", "改题" if loss == "after" else "初题")
    else:
        assert bool(m.header(SID)) == bool(m.rows(SID)) == (loss == "before")


@pytest.mark.parametrize("mode", ["mysql", "off"])
def test_new_empty_same_name_and_scoped_list(medium, monkeypatch, mode):
    m = medium
    monkeypatch.setenv("FINRAG_DB", mode)
    assert request(m, "list").json()["sessions"] == []
    result = request(m, "new").json()
    sid = result["session_id"]
    assert result["ok"] is True
    assert request(m, "new").json()["session_id"] == sid
    assert request(m, "read", sid).json()["messages"] == []
    for _ in range(2):
        assert request(m, "rename", sid).json()["ok"] is True
    assert request(m, "list").json()["sessions"][0]["title"] == "改题"
    assert request(m, "list", doc="B").json()["sessions"] == []
    assert request(m, "list", actor=8).json()["sessions"] == []
    assert request(m, "read", sid, actor=8).status_code == 404
    assert request(m, "delete", sid, actor=8).status_code == 404
    assert request(m, "read", sid, doc="B").status_code == 404
    assert request(m, "delete", sid).json()["ok"] is True
    failed(request(m, "rename", sid), "missing")
    assert request(m, "new").json()["session_id"] != sid
    assert result["storage"] == ("memory" if mode == "off" else "mysql")
    if mode == "off":
        assert not m.connections


def test_previous_reader_cannot_repopulate_history(medium, monkeypatch):
    m = medium
    m.seed(SID)
    original = store._fetch

    def held(sid, limit, **kwargs):
        result = original(sid, limit, **kwargs)
        m.started.set()
        assert m.release.wait(5)
        return result

    monkeypatch.setattr(store, "_fetch", held)
    with ThreadPoolExecutor(1) as pool:
        future = pool.submit(store.messages, SID)
        try:
            assert m.started.wait(5)
            assert request(m, "delete").json()["ok"] is True
        finally:
            m.release.set()
        assert future.result()[0]["content"] == "初题"
    assert not m.cache
    assert not store.messages(SID)
    assert not store.get(SID)


def test_delayed_old_cache_value_is_never_authoritative(medium):
    medium.seed(SID)
    medium.cache["finrag:sess:v1:" + SID] = [{"role": "user", "content": "过时"}]
    assert request(medium, "read").json()["messages"][0]["content"] == "初题"
    assert store.get(SID)[0]["content"] == "初题"


def test_existing_legacy_is_visible_and_can_be_renamed(medium, monkeypatch):
    monkeypatch.setattr(store, "legacy_owner", lambda: 7)
    medium.seed("old")
    assert request(medium, "read", "old").json()["messages"][0]["content"] == "初题"
    assert request(medium, "rename", "old").json()["ok"] is True
    assert medium.header("old") == ("A", "改题")


@pytest.mark.parametrize("action", ["read", "list"])
def test_failed_query_is_not_an_empty_result(medium, action):
    medium.seed(SID)
    medium.fail = "SELECT role" if action == "read" else "COUNT(s.id)"
    failed(request(medium, action), "unavailable")
    assert medium.rows(SID) == [("user", "初题")]
    assert not medium.commits


@pytest.mark.parametrize("action", ["delete", "clear", "rename"])
def test_mutation_checks_document_and_account(medium, action):
    medium.seed(SID)
    assert request(medium, action, actor=8).status_code == 404
    assert not medium.connections
    if action == "rename":
        resp = medium.client.post(
            "/sessions/rename", json=dict(session_id=SID, title="新名", doc_id="B")
        )
    else:
        resp = request(medium, action, doc="B")
    failed(resp, "missing")
    assert medium.rows(SID) == [("user", "初题")]
    assert medium.header(SID) == ("A", "初题")
    assert not medium.commits


@pytest.mark.parametrize("action", ["read", "new", "list", "rename", "delete", "clear"])
def test_blank_target_does_not_claim_to_be_empty(medium, action):
    response = request(medium, action, sid=" ", doc=" ")
    assert response.status_code == 400
    assert response.json()["status"] == "invalid"
    assert response.json()["ok"] is False
    assert not medium.connections


@pytest.mark.parametrize("action", ["new", "rename"])
def test_initial_statement_failure_is_a_failed_write(medium, action):
    medium.seed(SID)
    medium.fail = (
        "INSERT INTO session_meta" if action == "new" else "UPDATE session_meta"
    )
    failed(request(medium, action), "failed")
    assert medium.header(SID) == ("A", "初题")
    assert medium.rows(SID) == [("user", "初题")]
    assert len(medium.connections) == 1
    assert not medium.commits
    assert not store._sessions
