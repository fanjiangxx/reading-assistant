"""End-to-end practice requests with a synthetic clock, SQL store and model transport."""

import json
import sqlite3
from contextlib import contextmanager, nullcontext
from datetime import UTC, datetime, timedelta
from secrets import token_hex
from threading import Lock
from types import SimpleNamespace
from urllib.parse import quote
from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import auth
import expand_hits
import main
import metrics
import model_settings
import model_transport
import pipeline
import rate_limit
import session_store
import store
import stream_lifecycle as life
from answer_evidence import build_evidence, digest, source_window
from routers import model_settings as settings_router
from tests.test_sdk_stream import Wire, frame

EARLY = "五分钟后，重复学习比重复测试回忆得更多。"
LATE = "两天和一周后，重复测试的回忆效果更好。"
TEXT = EARLY + LATE
OTHER = "另一项实验的被试只阅读了一遍。"
QUESTION = "测验时间怎样改变两种复习方式的效果？"
HINT = "研究比较了哪些时间点？"
TASK = dict(question=QUESTION, hint=HINT, criterion=EARLY)
DIFF = dict(kind="conflict", quote=EARLY, claim="一直")
REPLY = "测试一直更好"
USERS = {10: "甲 读者", 20: "乙"}


class Cursor:
    def __init__(self, connection):
        self.raw = connection.cursor()

    def execute(self, sql, params=()):
        self.raw.execute(sql.replace("%s", "?"), params)
        self.rowcount = self.raw.rowcount
        return self.rowcount

    def fetchone(self):
        return self.raw.fetchone()


def credentials(uid):
    user = dict(id=uid, username=USERS[uid])
    return {"Authorization": "Bearer " + auth.create_access_token(user),
            "X-FinRAG-Account": quote(USERS[uid])}


def history(uid, chunks):
    sources = [source_window(c, origin="ask", retrieved=True, provided=True) for c in chunks]
    graph = dict(version=1, turn_id="turn", answer_version=digest("先前回答"),
                 scope=[chunks[0]["doc_id"]], sources=sources)
    return [dict(role="assistant", content="先前回答", meta={"evidence_v1": graph})]


def transport(rig, request):
    body = json.loads(request.content)
    rig.calls.append((request.url.host, body))
    assert request.headers["authorization"] == "Bearer " + rig.keys[request.url.host]
    if body.get("stream"):
        answer = "短时与延迟测验的结果不同 [part p.2]。"
        frames = [frame({"role": "assistant", "content": answer}), frame({}, rig.finish)]
        return httpx.Response(200, stream=Wire(frames), headers={"content-type": "text/event-stream"})
    assert request.extensions["timeout"]["read"] <= 30
    result = rig.plan.pop(0)
    if callable(result):
        result = result()
    if isinstance(result, Exception):
        raise result
    content, finish = result if isinstance(result, tuple) else (result, "stop")
    message = {"role": "assistant", "content": json.dumps(content, ensure_ascii=False)}
    data = {"choices": [{"finish_reason": finish, "message": message}],
            "usage": {"prompt_tokens": 17, "completion_tokens": 5}}
    return httpx.Response(200, json=data)


@pytest.fixture
def practice_env(monkeypatch):
    import practice_service
    import practice_store

    conn = sqlite3.connect(":memory:", check_same_thread=False, isolation_level=None)
    lock = Lock()
    state = SimpleNamespace(clock=datetime(2026, 1, 1, 18, 30, tzinfo=UTC), sql=conn, plan=[TASK, DIFF],
                            calls=[], usage=[], requests=[], limits=[], keys={})
    state.chunks = [dict(id="part", doc_id="A", page=2, text=TEXT),
                    dict(id="part", doc_id="B", page=2, text=OTHER)]
    state.rows = {f"s2-{u}-one": history(u, [state.chunks[i]]) for i, u in enumerate(USERS)}

    @contextmanager
    def cursor():
        with lock:
            yield Cursor(conn)

    practice_store.ensure_table.cache_clear()
    monkeypatch.setattr(practice_store, "cursor", cursor)
    monkeypatch.setattr(practice_service, "now", lambda: state.clock)
    monkeypatch.setattr(auth, "_fetch_user", lambda _, uid: dict(id=uid, username=USERS[uid]))
    monkeypatch.setenv("FINRAG_JWT_SECRET", token_hex(32))
    monkeypatch.setattr(rate_limit, "check", lambda key: (not state.limits.append(key), {}))
    monkeypatch.setattr(store, "load_chunks", lambda: state.chunks)
    monkeypatch.setattr(metrics, "record_llm_call", lambda **kw: state.usage.append(kw))
    monkeypatch.setattr(metrics, "record_request", lambda **kw: state.requests.append(kw))
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", lambda _, req: transport(state, req))
    entries = model_settings.ModelSessions()
    for module in (model_settings, model_transport, settings_router):
        monkeypatch.setattr(module, "sessions", entries)
    state.keys = {"api.openai.com": token_hex(24), "api.deepseek.com": token_hex(24)}
    custom = model_settings.candidate(dict(base_url="https://api.openai.com/v1", model="custom-model",
                                           api_key=state.keys["api.openai.com"]))
    entries.replace(10, custom, lambda _: None)
    monkeypatch.setenv("DEEPSEEK_API_KEY", state.keys["api.deepseek.com"])
    monkeypatch.setenv("DEEPSEEK_BASE_URL", "https://api.deepseek.com")
    monkeypatch.setenv("FINRAG_MODEL", "project-model")
    state.body = dict(sid="s2-10-one", turn_id="turn", source_id="part",
                      timezone="Asia/Shanghai", event_id=uuid4().hex)
    try:
        yield state
    finally:
        practice_store.ensure_table.cache_clear()
        entries.reset(10)
        conn.close()


@pytest.fixture
def rig(practice_env, monkeypatch):
    from routers import practice, security

    state = practice_env
    monkeypatch.setattr(session_store, "session_exists", state.rows.__contains__)
    monkeypatch.setattr(session_store, "messages", lambda sid, *, fresh: state.rows[sid] if fresh else [])
    app = FastAPI()
    app.add_exception_handler(security.AuthenticationRequired, security.unauthenticated_response)
    app.include_router(practice.router)
    state.client = TestClient(app, headers=credentials(10))
    try:
        yield state
    finally:
        state.client.close()


@pytest.fixture
def mounted(practice_env, monkeypatch):
    state = practice_env
    state.finish = "stop"
    state.password = token_hex(16)
    hashed = auth._password_hash.hash(state.password)

    def lookup(where, value):
        for uid, name in USERS.items():
            if (name if where == "username" else uid) == value:
                return dict(id=uid, username=name, password_hash=hashed)
        return None

    monkeypatch.setattr(auth, "_fetch_user", lookup)
    monkeypatch.setattr(session_store, "cursor", nullcontext)
    monkeypatch.setattr(session_store, "_sessions", {})
    monkeypatch.setattr(session_store, "_mem_meta", {})
    monkeypatch.setattr(session_store, "cache", SimpleNamespace(
        get_json=lambda _: None, delete=lambda _: None, bump=lambda _: None,
    ))
    for key in ("_LIVE", "_RID_DONE", "_RID_RESULT"):
        monkeypatch.setattr(life, key, {})
    for key in ("_RID_ACTIVE", "_STOPPED"):
        monkeypatch.setattr(life, key, set())
    monkeypatch.setenv("FINRAG_QUERY_REWRITE", "0")
    monkeypatch.setattr(pipeline, "retrieve", lambda *a, **kw: state.chunks[:1])
    monkeypatch.setattr(expand_hits, "load_chunks", lambda: state.chunks)
    state.client = TestClient(main.app)
    try:
        sign_in(state, 10)
        yield state
    finally:
        state.client.close()


def sign_in(state, uid):
    data = {"username": USERS[uid], "password": state.password}
    response = state.client.post("/auth/login", json=data)
    assert response.status_code == 200
    user = response.json()["user"]
    assert user["id"] == uid
    state.client.headers[auth.ACCOUNT_HEADER] = quote(user["username"])


def ask_for_practice(state, *, complete=True):
    client = state.client
    sid = client.post("/sessions/new", params={"doc_id": "A"}).json()["session_id"]
    state.finish = "stop" if complete else "length"
    question = dict(problem="两种复习方式有何区别？", doc_id="A", session_id=sid, rid=uuid4().hex)
    response = client.get("/ask", params=question)
    assert response.status_code == 200
    events = response.text.strip().split("\n\n")
    graphs = [json.loads(row.split("data: ", 1)[1]) for row in events if row.startswith("event: evidence")]
    last = client.get("/sessions/messages", params={"session_id": sid}).json()["messages"][-1]
    if not complete:
        assert not graphs
        assert last["meta"]["interrupted"] is True
        assert "evidence_v1" not in last["meta"]
        return state.body | {"sid": sid}
    graph, = graphs
    assert last["meta"]["evidence_v1"] == graph
    ref, = graph["claims"][0]["refs"]
    return state.body | dict(sid=sid, turn_id=graph["turn_id"], source_id=ref["source_id"], quote=EARLY)


def post(rig, body=None, **changes):
    return rig.client.post("/practice", json=(body or rig.body) | changes)


def ok(r):
    assert r.status_code == 200, r.status_code
    assert r.headers["cache-control"] == "no-store"
    return r.json()


def move(rig, card, action, **payload):
    event = dict(action=action, version=card["version"], event_id=uuid4().hex) | payload
    return rig.client.post("/practice/" + card["id"], json=event)


def test_closed_book_dispute_retry_schedule_and_due(rig, caplog):
    card = ok(post(rig))
    assert card["question"] == QUESTION
    path = "/practice/" + card["id"]
    assert card["status"] == "answering"
    assert card["version"] == 1
    assert card["hint"] is None
    assert card["feedback"] is None
    assert card["answer"] is None
    for text in (EARLY, LATE, HINT, "criterion", "先前回答", OTHER):
        assert text not in rig.client.get(path).text
    assert all(text not in str(rig.calls[0]) for text in (OTHER, "先前回答"))
    assert ok(post(rig, event_id=uuid4().hex)) == card
    assert ok(rig.client.get("/practice"))["active"]["id"] == card["id"]
    card = ok(move(rig, card, "draft", draft="我的草稿"))
    assert ok(rig.client.get(path))["draft"] == "我的草稿"
    assert move(rig, card, "rate", rating="Again").status_code == 409
    assert move(rig, card, "submit", answer="  ").status_code == 422
    rig.clock += timedelta(seconds=75)
    card = ok(move(rig, card, "submit", answer=REPLY))
    assert card["feedback"]["kind"] == "conflict"
    assert "一直" in card["feedback"]["message"]
    assert card["feedback"]["quote"] == EARLY
    assert card["source"]["text"] == TEXT
    assert card["source"]["doc_id"] == "A"
    assert not card["assisted"]
    assert not card["retry"]
    card = ok(move(rig, card, "dispute"))
    assert card["disputed"]
    assert card["feedback"]["kind"] == "self_check"
    assert not card["due_at"]
    card = ok(move(rig, card, "retry"))
    assert card["retry"]
    assert "text" not in card["source"]
    assert not any(card[k] for k in ("answer", "feedback", "draft"))
    card = ok(move(rig, card, "submit", answer="刚读完重读占优，延迟检测时检索练习更好"))
    assert card["feedback"]["kind"] == "self_check"
    event = uuid4().hex
    scheduled = ok(move(rig, card, "rate", rating="Good", event_id=event))
    assert ok(move(rig, card, "rate", rating="Good", event_id=event)) == scheduled
    assert move(rig, card, "rate", rating="Easy", event_id=event).status_code == 409
    assert move(rig, card, "rate", rating="Easy").status_code == 409
    assert scheduled["status"] == "scheduled"
    assert scheduled["rating"] == "Good"
    assert datetime.fromisoformat(scheduled["due_at"]) == rig.clock + timedelta(days=1)
    assert ok(rig.client.get("/practice")) == {"active": None, "due": None}
    assert move(rig, scheduled, "review").status_code == 409
    rig.clock += timedelta(days=1)
    assert ok(rig.client.get("/practice"))["due"]["id"] == card["id"]
    fresh = ok(move(rig, scheduled, "review"))
    assert not any(fresh[k] for k in ("assisted", "retry", "disputed", "answer", "hint", "feedback"))
    assert len(rig.calls) == len(rig.usage) == 2
    assert all(row["usage"]["total_tokens"] == 22 for row in rig.usage)
    assert all(host == "api.openai.com" and req["model"] == "custom-model" for host, req in rig.calls)
    assert all(x not in caplog.text for x in (REPLY, TEXT, *rig.keys.values()))


def test_real_evidence_graph_same_page_and_label_uses_only_selected_window(rig):
    lease = SimpleNamespace(scopes=["A", "B"], scope="A", answer="待核对的回答。")
    windows = [source_window(c, origin="search", retrieved=True, provided=True) for c in rig.chunks]
    graph = build_evidence(lease, windows)
    a, b = graph["sources"]
    assert a["id"] != b["id"]
    rig.rows[rig.body["sid"]] = [dict(role="assistant", content=lease.answer, meta={"evidence_v1": graph})]
    selection = dict(turn_id=graph["turn_id"], source_id=a["id"])
    assert post(rig, **selection, quote=OTHER).status_code == 409
    assert not rig.calls
    card = ok(post(rig, **selection, quote=EARLY))
    assert card["source"]["doc_id"] == "A"
    assert card["source"]["source_id"] == a["id"]
    request = json.loads(rig.calls[0][1]["messages"][1]["content"])
    assert request == {"text": EARLY}
    assert ok(move(rig, card, "reveal"))["source"]["text"] == EARLY


def test_spaced_recall_and_synonyms(rig):
    card = ok(post(rig))
    for n, (rating, gap) in enumerate([("Hard", 1), ("Good", 3), ("Easy", 7), ("Good", 14),
                                       ("Good", 30), ("Good", 30), ("Again", 1), ("Good", 3)]):
        if n:
            card = ok(move(rig, card, "review"))
        rig.plan = [dict(kind="aligned", claim="刚学完", quote=EARLY)]
        card = ok(move(rig, card, "submit", answer="刚学完多看几遍占优，隔几天则是回想更有帮助。"))
        assert card["feedback"]["kind"] == "aligned"
        assert "score" not in card
        card = ok(move(rig, card, "rate", rating=rating))
        rig.clock += timedelta(days=gap)
        assert datetime.fromisoformat(card["due_at"]) == rig.clock
    assert len(rig.calls) == 9
    data = json.loads(rig.sql.execute("SELECT payload FROM practice_cards_v1").fetchone()[0])
    assert len(data["history"]) == 8
    assert data["history"][1]["interval_seconds"] == 86400
    assert data["history"][0]["rating"] == "Hard"


def test_hint_reveal_skip_and_abandon(rig):
    card = ok(post(rig, quote=EARLY))
    assert LATE not in str(rig.calls)
    card = ok(move(rig, card, "hint"))
    assert card["assisted"]
    assert card["hint"] == HINT
    assert "text" not in card["source"]
    card = ok(move(rig, card, "reveal"))
    assert card["source"]["text"] == EARLY
    card = ok(move(rig, card, "submit", answer=REPLY))
    card = ok(move(rig, card, "rate", rating="Easy"))
    rig.clock += timedelta(days=1)
    skipped = ok(move(rig, card, "skip"))
    assert skipped["due_at"] == card["due_at"]
    assert ok(rig.client.get("/practice"))["due"]
    card = ok(move(rig, skipped, "review"))
    card = ok(move(rig, card, "hint"))
    rig.plan = [DIFF]
    card = ok(move(rig, card, "submit", answer=REPLY))
    card = ok(move(rig, card, "rate", rating="Good"))
    assert datetime.fromisoformat(card["due_at"]) == rig.clock + timedelta(days=1)
    abandoned = ok(move(rig, card, "abandon"))
    assert abandoned["status"] == "abandoned"
    assert not abandoned.get("due_at")
    assert not abandoned.get("question")
    assert not abandoned.get("source")
    rig.clock += timedelta(days=2)
    assert ok(rig.client.get("/practice")) == {"active": None, "due": None}
    assert ok(post(rig, quote=EARLY))["status"] == "abandoned"
    rig.plan = [TASK]
    assert ok(post(rig, quote=EARLY, event_id=uuid4().hex))["id"] != card["id"]
