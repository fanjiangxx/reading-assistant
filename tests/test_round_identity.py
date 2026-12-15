"""Round identity through real streaming routes, history and the E1 memory medium."""

import asyncio
import json
import re
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256

import pytest

from answer_evidence import source_window
from routers import chat
from tests import test_answer_evidence as proof
from tests import test_late_session as tx
from tests.test_stream_stop import request as asgi

lab = proof.lab
desk = proof.desk
medium = tx.medium
SID = tx.SID
anyio_backend = tx.anyio_backend


def history(m):
    result = m.client.get("/sessions/messages", params={"session_id": SID})
    assert result.status_code == 200
    return result.json()["messages"]


def payload(response, event):
    data, = [value for key, value in proof.events(response) if key == event]
    return json.loads(data)


def reconcile(response, question, answer):
    start = payload(response, "turn")
    key = start["question_id"]
    assert re.fullmatch("[0-9a-f]{32}", key)
    assert key == question["meta"]["question_id"] == answer["meta"]["question_id"]
    final = payload(response, "receipt")
    assert final["question_id"] == key
    version = sha256(answer["content"].encode()).hexdigest()
    assert final["answer_version"] == version
    if graph := answer["meta"].get("evidence_v1"):
        assert graph == payload(response, "evidence")
        assert graph["answer_version"] == version
        assert graph["turn_id"] == final["turn_id"] != key
    else:
        assert "turn_id" not in final
    return key


def competing_answers(m, monkeypatch):
    def answer(text):
        first = not m.started.is_set()
        m.sent.append(text)
        row = proof.A if first else proof.EXTRA
        if first:
            m.started.set()
            assert m.release.wait(6)
        return row

    def generate(text, **kwargs):
        row = answer(text)
        return [row], iter([(True, "", "同答")]), {"retrieved": [row]}

    def tutor(text, **kwargs):
        row = answer(text)
        window = source_window(row, origin="search", retrieved=True, provided=True)
        yield {"type": "token", "text": "同答"}
        yield {"type": "end", "answer": "同答", "hits": [row], "windows": [window]}

    monkeypatch.setattr(chat, "begin_ask", generate)
    monkeypatch.setattr(chat, "stream_tutor", tutor)


@pytest.mark.parametrize("route", tx.ROUTES)
@pytest.mark.parametrize("second", ["后问", "先问"])
@pytest.mark.parametrize("mode", ["mysql", "off"])
def test_reverse_same_answer_different_evidence(medium, monkeypatch, route, second, mode):
    m = medium
    monkeypatch.setenv("FINRAG_DB", mode)
    if mode == "mysql":
        m.seed(SID)
    else:
        monkeypatch.setattr(tx.store, "_sessions", {SID: []})
        monkeypatch.setattr(tx.store, "_mem_meta", {SID: "A"})
    competing_answers(m, monkeypatch)
    with ThreadPoolExecutor(1) as pool:
        future = pool.submit(tx.ask, m, route, text="先问")
        try:
            assert m.started.wait(6)
            later = tx.ask(m, route, rid="beta", text=second)
        finally:
            m.release.set()
        earlier = future.result()
    rows = history(m)
    q1, q2, a2, a1 = rows[-4:]
    assert [x["content"] for x in rows[-4:]] == ["先问", second, "同答", "同答"]
    assert m.sent == ["先问", second]
    for a, row in ((a1, proof.A), (a2, proof.EXTRA)):
        assert a["meta"]["evidence_v1"]["sources"][0]["id"] == row["id"]
    first_id = reconcile(earlier, q1, a1)
    assert first_id != reconcile(later, q2, a2)
    assert history(m) == rows
    assert tx.stop(m).headers["X-Question-Id"] == first_id
    assert tx.terminal(tx.ask(m, route)) == "duplicate"
    assert len(m.sent) == 2


def test_review_has_its_own_identity_and_retains_parent(desk):
    response = proof.first(desk)
    original = proof.graph(desk, response)
    body = proof.review(desk, original)
    desk.plan.append(proof.sdk.text_stream(proof.REVIEW, "stop"))
    review = desk.client.post(proof.POST, json=body)
    graph = proof.graph(desk, review)
    q, a, rq, ra = proof.history(desk)
    assert reconcile(response, q, a) != reconcile(review, rq, ra)
    assert graph["parent_turn_id"] == original["turn_id"] == rq["meta"]["parent_turn_id"]
    assert len(desk.bodies) == 2


@pytest.mark.parametrize("route", tx.ROUTES)
@pytest.mark.parametrize("end", ["stop", "failure", "before", "after"])
def test_terminal_only_attests_confirmed_write(medium, monkeypatch, route, end):
    m = medium
    m.seed(SID)
    tx.install(m, monkeypatch, wait=True, error=end == "failure")
    with ThreadPoolExecutor(1) as pool:
        future = pool.submit(tx.ask, m, route)
        try:
            assert m.started.wait(6)
            if end == "stop":
                stop = tx.stop(m)
            if end in ("before", "after"):
                m.lose = end
        finally:
            m.release.set()
        result = future.result()
    rows = history(m)
    assert tx.terminal(result) == ("stopped" if end == "stop" else "error")
    assert len(m.sent) == 1
    key = payload(result, "turn")["question_id"]
    assert key == rows[1]["meta"]["question_id"]
    if end in ("before", "after"):
        assert payload(result, "session_error")["question_id"] == key
        assert "event: receipt" not in result.text
        assert len(rows) == (3 if end == "after" else 2)
        if end == "after":
            assert rows[2]["meta"]["question_id"] == key
    else:
        assert reconcile(result, *rows[1:]) == key
        if end == "stop":
            assert stop.headers["X-Question-Id"] == key


@pytest.mark.anyio
@pytest.mark.parametrize("route", tx.ROUTES)
async def test_disconnect_preserves_turn_not_a_fake_success(medium, monkeypatch, route):
    from starlette.requests import ClientDisconnect

    m = medium
    m.seed(SID)
    tx.install(m, monkeypatch, wait=True)
    stream = bytearray()

    async def cut(msg):
        stream.extend(msg.get("body", b""))
        if b"event: token" in stream:
            assert await asyncio.to_thread(m.started.wait, 5)
            asyncio.get_running_loop().call_soon(m.release.set)
            raise OSError("closed")

    try:
        await asgi(route, dict(session_id=SID, doc_id="A", rid="alpha", problem="中断"),
                   on_send=cut, spec="2.4")
    except* ClientDisconnect:
        pass
    finally:
        m.release.set()
    old, q, a = history(m)
    assert not (old.get("meta") or {}).get("question_id")
    assert a["meta"]["interrupted"]
    assert m.sent == ["中断"]
    key = a["meta"]["question_id"]
    assert q["meta"]["question_id"] == key
    assert key.encode() in stream
    assert b"event: receipt" not in stream


def test_unconfirmed_start_has_no_success_and_no_extra_call(medium, monkeypatch):
    m = medium
    m.seed(SID)
    tx.install(m, monkeypatch)
    m.lose = "after"
    result = tx.ask(m, "/ask")
    assert tx.terminal(result) == "error"
    assert "event: turn" not in result.text
    assert "event: receipt" not in result.text
    assert not m.sent
    assert history(m)[-1]["meta"]["question_id"]


def test_scope_legacy_and_rid_do_not_claim_an_answer(medium, monkeypatch):
    m = medium
    m.seed(SID)
    tx.install(m, monkeypatch)
    response = tx.ask(m, "/ask")
    old, question, answer = history(m)
    assert not (old.get("meta") or {}).get("question_id")
    key = reconcile(response, question, answer)
    for path in ("/sessions/messages", "/sessions/stop"):
        call = m.client.get if path.endswith("messages") else m.client.post
        denied = call(path, params=dict(session_id=SID, rid="alpha"), headers={"actor": "8"})
        assert denied.status_code in (403, 404)
        assert key not in denied.text
        assert "X-Question-Id" not in denied.headers
    assert tx.terminal(tx.ask(m, "/ask", doc="B", rid="beta")) == "error"
    assert m.sent == ["慢问"]
    assert history(m) == [old, question, answer]


@pytest.mark.parametrize("mode", ["mysql", "off"])
def test_answer_cannot_attach_to_replaced_user_identity(medium, monkeypatch, mode):
    m = medium
    tx.install(m, monkeypatch, wait=True)
    monkeypatch.setenv("FINRAG_DB", mode)
    if mode == "mysql":
        m.seed(SID)
    else:
        tx.store._sessions[SID] = []
        tx.store._mem_meta[SID] = "A"
    with ThreadPoolExecutor(1) as pool:
        future = pool.submit(tx.ask, m, "/ask")
        try:
            assert m.started.wait(5)
            if mode == "mysql":
                m.reader.execute("UPDATE sessions SET meta = NULL WHERE session_id = ?", (SID,))
            else:
                tx.store._sessions[SID][-1]["meta"].clear()
        finally:
            m.release.set()
        response = future.result()
    assert tx.terminal(response) == "error"
    assert payload(response, "session_error")["status"] == "missing"
    assert "event: receipt" not in response.text
    assert m.sent == ["慢问"]
    assert all(row["role"] == "user" for row in history(m))


def test_refusal_is_linked_without_a_graph(medium, monkeypatch):
    m = medium
    m.seed(SID)
    monkeypatch.setattr(chat, "begin_ask", lambda *a, **kw: ([], iter([(False, "", "")]), {}))
    result = tx.ask(m, "/ask")
    assert tx.terminal(result) == "refused"
    assert "event: evidence" not in result.text
    reconcile(result, *history(m)[1:])
