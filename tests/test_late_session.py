"""Real HTTP and streaming entry points with bounded, controllable output."""

import asyncio
from concurrent.futures import ThreadPoolExecutor
from threading import Event

import pytest

import session_store as store
import stream_lifecycle as life
from routers import chat
from tests import test_answer_evidence as proof
from tests.session_medium import medium as medium
from tests.test_session_transactions import SID, failed, request

lab = proof.lab
desk = proof.desk
ROUTES = ["/ask", "/tutor"]


def install(m, mp, *, wait=False, error=False):
    def chunks(question, tutor, history):
        m.histories.append([row["content"] for row in history])
        m.sent.append(question)
        yield {"type": "token", "text": "首"} if tutor else (True, "", "首")
        if wait and not m.started.is_set():
            m.started.set()
            assert m.release.wait(6)
        if error:
            raise RuntimeError("interrupted")
        yield {"type": "token", "text": "末"} if tutor else (True, "", "末")

    mp.setattr(
        chat,
        "begin_ask",
        lambda text, **kw: ([], chunks(text, False, kw["history"]), {}),
    )
    mp.setattr(
        chat, "stream_tutor", lambda text, **kw: chunks(text, True, kw["history"])
    )


def ask(m, route, sid=SID, doc="A", rid="alpha", text="慢问"):
    return m.client.get(
        route, params=dict(session_id=sid, doc_id=doc, rid=rid, problem=text)
    )


def stop(m):
    return m.client.post("/sessions/stop", params=dict(session_id=SID, rid="alpha"))


def terminal(response):
    assert response.status_code == 200
    return response.text.strip().split("data: ")[-1]


@pytest.mark.parametrize("route", ROUTES)
@pytest.mark.parametrize("mutation", ["delete", "clear"])
@pytest.mark.parametrize("end", ["normal", "stop", "interrupted"])
def test_mutation_wins_before_late_end(medium, monkeypatch, route, mutation, end):
    m = medium
    install(m, monkeypatch, wait=True, error=end == "interrupted")
    m.seed(SID)
    other = "s2-7-next"
    m.seed(other, "B")
    with ThreadPoolExecutor(1) as pool:
        future = pool.submit(ask, m, route)
        try:
            assert m.started.wait(6)
            assert len(m.rows(SID)) == 2
            assert request(m, mutation).json()["ok"] is True
            m.assert_removed(SID)
            if end == "stop":
                answer = stop(m)
            if end != "interrupted":
                assert terminal(ask(m, route, other, "B", "beta", "新问")) == "ok"
                assert len(m.rows(other)) == 3
        finally:
            m.release.set()
        response = future.result()
    m.assert_removed(SID)
    if end == "stop":
        failed(answer, "missing")
        failed(stop(m), "missing")
    assert terminal(response) == "error"
    assert "event: session_error" in response.text
    assert not life._LIVE
    assert not life._RID_ACTIVE
    assert m.sent == (["慢问"] if end == "interrupted" else ["慢问", "新问"])
    assert not store._sessions


@pytest.mark.parametrize("route", ROUTES)
@pytest.mark.parametrize("end", ["normal", "stop", "interrupted"])
def test_committed_end_before_mutation(medium, monkeypatch, route, end):
    m = medium
    install(m, monkeypatch, wait=end == "stop", error=end == "interrupted")
    m.seed(SID)
    with ThreadPoolExecutor(1) as pool:
        future = pool.submit(ask, m, route)
        try:
            if end == "stop":
                assert m.started.wait(5)
                assert stop(m).json() == dict(ok=True, status="stopped")
        finally:
            m.release.set()
        result = future.result()
    assert (
        terminal(result)
        == {"stop": "stopped", "interrupted": "error", "normal": "ok"}[end]
    )
    assert len(m.rows(SID)) == 3
    assert m.rows(SID)[-1][0] == "assistant"
    assert request(m, "delete").json()["ok"] is True
    m.assert_removed(SID)
    assert len(m.sent) == 1
    for number, transactional, sql in m.log:
        if sql.startswith(("INSERT INTO sessions ", "DELETE FROM sessions ")):
            assert transactional
            assert any(
                n == number and "session_meta" in stmt and "FOR UPDATE" in stmt
                for n, _, stmt in m.log
            )


@pytest.mark.parametrize("route", ROUTES)
@pytest.mark.parametrize("failure", ["lost", "update", "offline", "gone", "book"])
def test_no_generation_without_admission(medium, monkeypatch, route, failure):
    m = medium
    install(m, monkeypatch)
    if failure != "gone":
        m.seed(SID)
    m.lose = "after" if failure == "lost" else ""
    m.fail = "UPDATE session_meta" if failure == "update" else ""
    m.offline = failure == "offline"
    result = ask(m, route, doc="B" if failure == "book" else "A")
    assert not m.sent
    assert terminal(result) == "error"
    assert "event: session_error" in result.text
    assert len(m.rows(SID)) == {"gone": 0, "lost": 2}.get(failure, 1)
    assert not store._sessions
    assert not life._LIVE
    assert terminal(ask(m, route)) == "duplicate"


@pytest.mark.parametrize("route", ROUTES)
@pytest.mark.parametrize("end", ["normal", "stop", "interrupted"])
@pytest.mark.parametrize("failure", ["before", "after", "update", "offline"])
def test_no_retry_of_failed_or_unconfirmed_end(
    medium, monkeypatch, route, end, failure
):
    m = medium
    install(m, monkeypatch, wait=True, error=end == "interrupted")
    m.seed(SID)
    with ThreadPoolExecutor(1) as pool:
        future = pool.submit(ask, m, route)
        try:
            assert m.started.wait(5)
            loss = failure in ("before", "after")
            m.lose = failure if loss else ""
            m.fail = "UPDATE session_meta" if failure == "update" else ""
            m.offline = failure == "offline"
            if end == "stop":
                result = stop(m)
        finally:
            m.release.set()
        response = future.result()
    state = "unconfirmed" if loss else "unavailable" if m.offline else "failed"
    if end == "stop":
        failed(result, state)
    failed(stop(m), state)
    assert terminal(response) == "error"
    assert "event: session_error" in response.text
    assert state in response.text
    assert len(m.rows(SID)) == (3 if failure == "after" else 2)
    assert len([x for x in m.log if "INSERT INTO sessions " in x[2]]) == (
        1 if m.offline else 2
    )
    assert len(m.sent) == 1
    assert not store._sessions
    assert not life.finished_digest(SID, "alpha")


@pytest.mark.parametrize("route", ROUTES)
def test_two_connections_delete_queued_behind_final_insert(medium, monkeypatch, route):
    m = medium
    install(m, monkeypatch)
    m.seed(SID)
    queued = Event()
    writers = set()

    def barrier(n, sql, args):
        if "INSERT INTO sessions " in sql and args[1] == "assistant":
            writers.add(n)
            m.started.set()
            assert m.release.wait(6)
        if m.started.is_set() and n not in writers:
            queued.set()

    m.before = barrier
    with ThreadPoolExecutor(2) as pool:
        stream = pool.submit(ask, m, route)
        try:
            assert m.started.wait(5)
            removal = pool.submit(request, m, "delete")
            assert queued.wait(5)
            assert m.locks[SID].locked()
        finally:
            m.release.set()
        assert terminal(stream.result()) == "ok"
        assert removal.result().json()["ok"] is True
    m.assert_removed(SID)
    assert len(m.sent) == 1


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.mark.anyio
@pytest.mark.parametrize("route", ROUTES)
@pytest.mark.parametrize("action", ["clear", "delete", "lost"])
async def test_disconnect_does_not_forge_a_receipt(medium, monkeypatch, route, action):
    from starlette.requests import ClientDisconnect

    from tests.test_stream_stop import request as asgi

    m = medium
    m.seed(SID)
    install(m, monkeypatch, wait=True)
    observed = []
    query = dict(session_id=SID, doc_id="A", rid="alpha", problem="断流")

    async def cut(msg):
        if b"event: token" in msg.get("body", b""):
            assert await asyncio.to_thread(m.started.wait, 5)
            if action == "lost":
                m.lose = "after"
            else:
                path = "/session/clear" if action == "clear" else "/sessions/delete"
                assert (await asgi(path, query, method="POST"))["ok"] is True
            observed.append(action)
            asyncio.get_running_loop().call_soon(m.release.set)
            raise OSError("closed")

    try:
        await asgi(route, query, on_send=cut, spec="2.4")
    except* ClientDisconnect:
        observed.append("closed")
    finally:
        m.release.set()
    assert observed == [action, "closed"]
    assert m.sent == ["断流"]
    assert not life._LIVE
    assert not life._RID_ACTIVE
    if action == "lost":
        assert len(m.rows(SID)) == 3
        assert "已中断" in m.rows(SID)[-1][1]
        assert life.stop_session(SID, "alpha") == "unconfirmed"
    else:
        m.assert_removed(SID)
        assert life.stop_session(SID, "alpha") == "missing"


@pytest.mark.parametrize("route", ROUTES)
def test_recreated_header_cannot_adopt_old_reply(medium, monkeypatch, route):
    m = medium
    m.seed(SID)
    install(m, monkeypatch, wait=True)
    with ThreadPoolExecutor(1) as pool:
        conversation = pool.submit(ask, m, route)
        try:
            assert m.started.wait(6)
            assert request(m, "clear").json()["ok"] is True
            m.seed(SID, title="重建题")
        finally:
            m.release.set()
        result = conversation.result()
    assert terminal(result) == "error"
    assert "missing" in result.text
    assert m.rows(SID) == [("user", "重建题")]
    assert m.sent == ["慢问"]
    assert m.histories == [["初题"]]


@pytest.mark.parametrize("route", ROUTES)
@pytest.mark.parametrize("mode", ["mysql", "off"])
def test_reuse_deleted_legacy_id_does_not_create_a_new_session(
    medium, monkeypatch, route, mode
):
    m = medium
    monkeypatch.setenv("FINRAG_DB", mode)
    install(m, monkeypatch)
    monkeypatch.setattr(store, "legacy_owner", lambda: 7)
    if mode == "mysql":
        m.seed("old")
    else:
        store.append("old", "user", "初题", "A")
    assert terminal(ask(m, route, sid="old")) == "ok"
    assert m.histories == [["初题"]]
    assert [msg["content"] for msg in store.messages("old")] == ["初题", "慢问", "首末"]
    assert request(m, "delete", sid="old").json()["ok"] is True
    assert terminal(ask(m, route, sid="old", rid="again")) == "error"
    assert m.sent == ["慢问"]
    assert not store.messages("old")


def test_review_outage_before_headers_has_one_negative_receipt(medium):
    m = medium
    m.offline = True
    payload = dict(sid=SID, rid="r", question="复核？", selections=[], turn_id="parent")
    failed(m.client.post("/ask/evidence", json=payload), "unavailable")
    assert not m.sent
    assert not life._LIVE


@pytest.mark.parametrize("route", ROUTES)
@pytest.mark.parametrize("mode", ["mysql", "off"])
def test_explicit_first_turn_scope_never_moves_or_exports_a_session(
    medium, monkeypatch, mode, route
):
    m = medium
    monkeypatch.setenv("FINRAG_DB", mode)
    install(m, monkeypatch)
    sid = request(m, "new").json()["session_id"]
    params = dict(session_id=sid, doc_id="B", problem="本轮范围")
    assert terminal(m.client.get(route, params=dict(params, rid="other"))) == "error"
    assert not m.sent
    first = m.client.get(route, params=dict(params, doc_ids="B", rid="one"))
    assert terminal(first) == "ok"
    assert m.histories == [[]]
    assert request(m, "list", doc="B").json()["sessions"] == []
    assert request(m, "list").json()["sessions"][0]["session_id"] == sid
    assert len(request(m, "read", sid).json()["messages"]) == 2
    failed(request(m, "read", sid, doc="B"), "missing")
    later = m.client.get(route, params=dict(params, doc_ids="B", rid="two"))
    assert terminal(later) == "error"
    assert m.sent == ["本轮范围"]
    assert len(store.messages(sid)) == 2


def test_review_uses_the_validated_parent_without_moving_the_session(desk):
    desk.sid = desk.client.post("/sessions/new", params={"doc_id": "B"}).json()[
        "session_id"
    ]
    original = proof.graph(desk, proof.first(desk))
    body = proof.review(desk, original)
    desk.plan.append(proof.sdk.text_stream(proof.REVIEW, "stop"))
    result = proof.graph(desk, desk.client.post(proof.POST, json=body))
    assert result["parent_turn_id"] == original["turn_id"]
    assert result["selections"] == body["selections"]
    assert len(desk.bodies) == 2
    assert len(proof.history(desk)) == 4
    rows = desk.client.get("/sessions", params={"doc_id": "B"}).json()["sessions"]
    assert rows[0]["session_id"] == desk.sid


@pytest.mark.parametrize("route", ROUTES)
@pytest.mark.parametrize("action", ["delete", "clear"])
@pytest.mark.parametrize("end", ["stop", "interrupted"])
def test_removal_after_decision_before_answer_write(
    medium, monkeypatch, route, action, end
):
    m = medium
    m.seed(SID)
    install(m, monkeypatch, wait=end == "stop", error=end == "interrupted")
    deciding, allow_write = Event(), Event()
    append = life.append

    def paused(sid, role, *args, **kwargs):
        if role == "assistant":
            deciding.set()
            assert allow_write.wait(6)
        return append(sid, role, *args, **kwargs)

    monkeypatch.setattr(life, "append", paused)
    with ThreadPoolExecutor(2) as pool:
        stream = pool.submit(ask, m, route)
        try:
            if end == "stop":
                assert m.started.wait(5)
                stopping = pool.submit(stop, m)
            assert deciding.wait(5)
            assert request(m, action).json()["ok"] is True
            m.assert_removed(SID)
        finally:
            allow_write.set()
            m.release.set()
        result = stream.result()
    m.assert_removed(SID)
    if end == "stop":
        failed(stopping.result(), "missing")
    assert terminal(result) == "error"
    assert "event: session_error" in result.text
    assert m.sent == ["慢问"]
    assert not life._LIVE
