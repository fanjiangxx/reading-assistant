"""Authenticated traffic with two synthetic identities and no external storage."""

import json
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from secrets import token_hex
from threading import Event
from types import SimpleNamespace
from urllib.parse import quote

import httpx
import pytest
from fastapi.testclient import TestClient

import auth
import expand_hits
import gateway
import main
import model_settings
import pipeline
import session_store as store
import tutor_agent
from routers import sessions
from tests.test_model_settings import generated
from tests.test_session_store import FakeCursor

SETTING = "/settings/model"
ACCOUNT = "X-FinRAG-Account"
CHANGED = "X-FinRAG-Account-Changed"
USERS = {91: "甲 +/🌱!~*'()", 92: "另一位读者"}
DOC = {"doc_id": "unit"}
QUESTION = {"problem": "继续讲解"}
MUTATIONS = [
    ("POST", "/session/clear"), ("POST", "/sessions/rename"),
    ("POST", "/sessions/delete"), ("POST", "/stop"), ("POST", "/sessions/stop"),
]
READS = [("GET", "/sessions/messages"), ("GET", "/ask"), ("GET", "/tutor")]


def page(uid):
    client = TestClient(main.app)
    user = {"id": uid, "username": USERS[uid]}
    client.cookies.set(auth.COOKIE_NAME, auth.create_access_token(user))
    client.headers[ACCOUNT] = quote(user["username"], safe="!~*'()")
    return client


@pytest.fixture
def lab(monkeypatch):
    monkeypatch.setenv("FINRAG_JWT_SECRET", token_hex(32))
    monkeypatch.setenv("DEEPSEEK_BASE_URL", "https://api.openai.com/v1")
    monkeypatch.setenv("FINRAG_MODEL", "unit-default")
    monkeypatch.setenv("DEEPSEEK_API_KEY", token_hex(32))
    monkeypatch.setenv("FINRAG_QUERY_REWRITE", "1")
    monkeypatch.setenv("LANGSMITH_TRACING", "false")
    monkeypatch.setattr(auth, "_fetch_user", lambda _, uid: {"id": uid, "username": USERS[uid]})
    monkeypatch.setattr(store, "_sessions", {})
    monkeypatch.setattr(store, "_mem_meta", {})
    monkeypatch.setattr(store, "cursor", nullcontext)
    monkeypatch.setattr(store, "cache", SimpleNamespace(
        get_json=lambda _: None, delete=lambda _: None, bump=lambda _: None,
    ))
    monkeypatch.setattr(gateway, "_client", None)
    hit = {"id": "sample", "doc_id": DOC["doc_id"], "page": 1, "text": "练习摘录"}
    monkeypatch.setattr(pipeline, "retrieve", lambda *a, **kw: [hit])
    for module in (tutor_agent, sessions, expand_hits):
        monkeypatch.setattr(module, "load_chunks", lambda: [hit])
    monkeypatch.setattr(tutor_agent, "ensure_indexed", lambda _: None)
    monkeypatch.setattr(tutor_agent, "ensure_bm25", lambda _: None)
    state = SimpleNamespace(
        a=page(91), b=page(92), served=generated, calls=[], limits=[], reflected=False,
        draft=dict(base_url="https://api.deepseek.com", model="unit", api_key=token_hex(32)),
    )

    def send(_transport, request):
        body = json.loads(request.read())
        state.calls.append(body["model"])
        state.reflected |= state.draft["api_key"][:16] in str(body)
        return state.served(body)

    def check(identity):
        state.limits.append(identity)
        return True, {}

    monkeypatch.setattr(main.rate_limit, "check", check)
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", send)
    yield state
    for uid in USERS:
        model_settings.sessions.reset(uid)
    state.a.close()
    state.b.close()


def new_session(client):
    response = client.post("/sessions/new", params=DOC)
    assert response.status_code == 200
    return response.json()["session_id"]


def access(client, method, path, sid):
    payload = {"session_id": sid, "title": "改名"} if path.endswith("rename") else None
    return client.request(method, path, params=dict(QUESTION, session_id=sid), json=payload)


@pytest.mark.parametrize(("method", "path"), [
    ("GET", SETTING), ("POST", SETTING + "/test"), ("PUT", SETTING), ("DELETE", SETTING),
    ("POST", "/sessions/new"), ("GET", "/sessions"), ("GET", "/stats"),
    ("POST", "/auth/logout"), *READS, *MUTATIONS,
])
def test_old_page_cannot_act_after_cookie_changes(lab, method, path):
    assert lab.a.get("/auth/me").json()["user"]["id"] == 91
    lab.a.cookies.update(lab.b.cookies)
    sid = new_session(lab.b)
    store.append(sid, "user", "保留消息", DOC["doc_id"])
    body = {
        ("PUT", SETTING): lab.draft,
        ("POST", SETTING + "/test"): {},
        ("POST", "/sessions/rename"): {"session_id": sid, "title": "改名"},
    }
    response = lab.a.request(method, path, params=dict(QUESTION, **DOC, session_id=sid),
                             json=body.get((method, path)))
    assert response.status_code == 409
    assert response.headers[CHANGED] == "1"
    assert not lab.calls
    assert not lab.limits
    assert lab.a.get("/auth/me").json()["user"]["id"] == 92
    assert list(store._sessions) == [sid]
    assert [msg["content"] for msg in store.messages(sid)] == ["保留消息"]


def test_account_confirmation_is_not_authorization(lab):
    header = lab.a.headers[ACCOUNT]
    anonymous = TestClient(main.app).get(SETTING, headers={ACCOUNT: header})
    assert anonymous.status_code == 401
    assert lab.a.get(SETTING).status_code == 200
    assert lab.a.get("/stats").status_code == 200
    for headers in ({ACCOUNT: ""}, {ACCOUNT: "%"}, [(ACCOUNT, header), (ACCOUNT, header)]):
        response = lab.a.get(SETTING, headers=headers)
        assert response.status_code == 409
        assert response.headers[CHANGED] == "1"
    lab.a.headers.pop(ACCOUNT)
    assert lab.a.get(SETTING).status_code == 200
    assert lab.a.get("/stats").status_code == 200


def test_same_account_reset_supersedes_inflight_save_without_account_marker(lab):
    started, resume = Event(), Event()

    def blocked(body):
        started.set()
        assert resume.wait(5)
        return generated(body)

    lab.served = blocked
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(lab.a.put, SETTING, json=lab.draft)
        try:
            assert started.wait(4)
            assert page(91).delete(SETTING).status_code == 200
        finally:
            resume.set()
        result = future.result()
    assert result.status_code == 409
    assert CHANGED not in result.headers
    assert lab.a.get(SETTING).json()["source"] == "default"


def test_new_and_empty_sessions_are_owned_and_unassigned_history_stays_private(lab):
    store.append("legacy", "user", "旧历史", DOC["doc_id"])
    first = new_session(lab.a)
    second = new_session(lab.b)
    assert first != second
    assert new_session(lab.a) == first
    for client, sid in ((lab.a, first), (lab.b, second)):
        listing = client.get("/sessions", params=DOC).json()["sessions"]
        assert {row["session_id"] for row in listing} == {sid}
        for method, path in (*MUTATIONS, *READS):
            assert access(client, method, path, "legacy").status_code == 404
    assert store.messages("legacy")[0]["content"] == "旧历史"
    assert not lab.calls


@pytest.mark.parametrize(("method", "path"), [*MUTATIONS, *READS])
def test_other_account_cannot_read_change_or_reuse_an_owned_session(lab, method, path):
    sid = new_session(lab.a)
    assert access(lab.a, "GET", "/ask", sid).status_code == 200
    assert lab.b.put(SETTING, json=lab.draft).status_code == 200
    lab.calls.clear()
    lab.b.headers.pop(ACCOUNT)
    denied = access(lab.b, method, path, sid)
    assert denied.status_code == 404
    assert CHANGED not in denied.headers
    assert not lab.calls
    assert not lab.b.get("/sessions", params=DOC).json()["sessions"]
    assert len(store.messages(sid)) == 2


@pytest.mark.parametrize("path", ["/ask", "/tutor"])
@pytest.mark.parametrize("mode", ["stop", "done", "eof", "followed", "full", "reasoning", "tool"])
def test_stream_fragments_never_reach_history_or_a_later_model(lab, mode, path, caplog):
    assert lab.a.put(SETTING, json=lab.draft).status_code == 200
    sid = new_session(lab.a)
    value = lab.draft["api_key"]
    segment = value[:16]

    def upstream(body):
        pieces = list(value if mode == "full" else segment)
        if mode == "followed":
            pieces.append("。")
        if mode == "stop":
            pieces = [segment]
        lines = generated(body, pieces).text.split("\n\n")
        if mode in {"eof", "done"}:
            lines = lines[:-3] + (["data: [DONE]"] if mode == "done" else [])
        if mode in {"reasoning", "tool"}:
            for i, piece in enumerate(pieces):
                frame = json.loads(lines[i][6:])
                delta = {"reasoning_content": piece} if mode == "reasoning" else {
                    "tool_calls": [{"index": 0, "function": {"arguments": piece}}]
                }
                frame["choices"][0]["delta"] = delta
                lines[i] = "data: " + json.dumps(frame)
        return httpx.Response(200, text="\n\n".join(lines) + "\n\n",
                              headers={"content-type": "text/event-stream"})

    lab.served = upstream
    result = access(lab.a, "GET", path, sid)
    assert "data: error" in result.text
    history = access(lab.a, "GET", "/sessions/messages", sid).text
    assert all(segment not in t for t in (result.text, history, caplog.text))
    lab.served = generated
    assert lab.a.delete(SETTING).status_code == 200
    assert "data: ok" in access(lab.a, "GET", "/ask", sid).text
    assert not lab.reflected
    assert access(lab.b, "GET", "/ask", sid).status_code == 404


def test_nonstream_fragment_invalidates_probe_and_rewrite(lab):
    def reflected(body):
        return generated(body, lab.draft["api_key"][:16])

    lab.served = reflected
    assert lab.a.put(SETTING, json=lab.draft).status_code == 502
    lab.served = generated
    assert lab.a.put(SETTING, json=lab.draft).status_code == 200
    sid = new_session(lab.a)
    store.append(sid, "user", "前文", DOC["doc_id"])
    lab.served = lambda body: generated(body) if body.get("stream") else reflected(body)
    response = access(lab.a, "GET", "/ask", sid)
    assert "data: ok" in response.text
    assert all(lab.draft["api_key"][:16] not in v for v in (response.text, str(store.messages(sid))))
    assert not lab.reflected


@pytest.mark.parametrize("path", ["/ask", "/tutor"])
def test_normal_short_answer_still_completes(lab, path):
    assert lab.a.put(SETTING, json=lab.draft).status_code == 200
    lab.served = lambda body: generated(body, ["好", "的"])
    response = access(lab.a, "GET", path, new_session(lab.a))
    assert "data: ok" in response.text
    assert "data: 好" in response.text


def test_rename_authorizes_body_even_when_query_belongs_to_caller(lab):
    target = new_session(lab.a)
    own = new_session(lab.b)
    denied = lab.b.post("/sessions/rename", params={"session_id": own},
                        json={"session_id": target, "title": "改名"})
    assert denied.status_code == 404


def test_legacy_default_cannot_echo_credential_or_be_probed(lab, monkeypatch):
    value = token_hex(32)
    monkeypatch.setenv("DEEPSEEK_BASE_URL", "https://unit.invalid/v1")
    monkeypatch.setenv("DEEPSEEK_API_KEY", value)
    assert lab.a.get(SETTING).json()["base_url"] == ""
    assert lab.a.post(SETTING + "/test", json={}).is_error
    assert not lab.calls
    lab.served = lambda body: generated(body, value[:16])
    response = access(lab.a, "GET", "/ask", new_session(lab.a))
    assert "data: error" in response.text
    assert all(value[:16] not in text for text in (response.text, str(store._sessions)))


def test_reasoning_tail_does_not_buffer_the_following_long_answer(lab):
    assert lab.a.put(SETTING, json=lab.draft).status_code == 200

    def upstream(body):
        first = json.loads(generated(body).text.split("\n")[0][6:])
        first["choices"][0]["delta"] = {"reasoning_content": lab.draft["api_key"][0]}
        stream = "data: " + json.dumps(first) + "\n\n" + generated(body, ["答"] * 400).text
        return httpx.Response(200, text=stream, headers={"content-type": "text/event-stream"})

    lab.served = upstream
    response = access(lab.a, "GET", "/ask", new_session(lab.a))
    assert "data: ok" in response.text
    assert response.text.count("data: 答") == 400


def test_real_tutor_tool_round_still_completes(lab, monkeypatch):
    calls = []
    monkeypatch.setattr(tutor_agent, "retrieve", lambda q, **kw: calls.append(q) or [])
    assert lab.a.put(SETTING, json=lab.draft).status_code == 200

    def upstream(body):
        if any(message["role"] == "tool" for message in body["messages"]):
            return generated(body)
        lines = generated(body).text.split("\n\n")
        first, end = (json.loads(line[6:]) for line in lines[:2])
        tool = {"index": 0, "id": "call_1", "type": "function",
                "function": {"name": "search_book", "arguments": json.dumps({"query": "片段"})}}
        first["choices"][0]["delta"] = {"role": "assistant", "tool_calls": [tool]}
        end["choices"][0]["finish_reason"] = "tool_calls"
        stream = "".join("data: " + json.dumps(frame) + "\n\n" for frame in (first, end))
        return httpx.Response(200, text=stream + "data: [DONE]\n\n",
                              headers={"content-type": "text/event-stream"})

    lab.served = upstream
    result = access(lab.a, "GET", "/tutor", new_session(lab.a))
    assert "data: ok" in result.text
    assert "data: 回答" in result.text
    assert calls == ["片段"]


def test_database_queries_filter_ownership_before_reuse_and_limit(lab, monkeypatch):
    first = new_session(lab.a)
    second = new_session(lab.b)
    cur = FakeCursor()
    monkeypatch.setattr(store, "cursor", lambda: cur)
    monkeypatch.setattr(cur, "fetchone", lambda: (first,))
    monkeypatch.setattr(cur, "fetchall", lambda: [(sid, "", None, 0) for sid in (first, second)])
    scoped = new_session(lab.b)
    assert scoped != first
    rows = lab.b.get("/sessions", params=DOC).json()["sessions"]
    assert [row["session_id"] for row in rows] == [second]
    reuse, _, listing = cur.queries
    assert "LIKE" in reuse[0]
    assert "LIKE" in listing[0]
    assert reuse[1][1] == listing[1][2]
    assert not first.startswith(reuse[1][1].removesuffix("%"))
    assert scoped.startswith(reuse[1][1].removesuffix("%"))


def test_one_frame_with_two_output_channels_holds_partial_text(lab):
    assert lab.a.put(SETTING, json=lab.draft).status_code == 200

    def upstream(body):
        first = json.loads(generated(body).text.split("\n")[0][6:])
        parts = []
        for piece in lab.draft["api_key"][:16]:
            first["choices"][0]["delta"] = {"content": piece, "reasoning_content": "想"}
            parts.append("data: " + json.dumps(first) + "\n\n")
        return httpx.Response(200, text="".join(parts) + "data: [DONE]\n\n",
                              headers={"content-type": "text/event-stream"})

    lab.served = upstream
    response = access(lab.a, "GET", "/ask", new_session(lab.a))
    assert "data: error" in response.text
    assert "answering" not in response.text
