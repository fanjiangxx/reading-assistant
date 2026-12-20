"""Exercise the actual SSE producer and request teardown before loop shutdown."""

import asyncio
from threading import Event
from types import SimpleNamespace
from urllib.parse import urlencode

import pytest
from starlette.requests import ClientDisconnect

import expand_hits
import gateway
import main
import pipeline
import stream_lifecycle as lifecycle
import tutor_agent
from routers import chat

pytestmark = pytest.mark.anyio


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture(params=["/ask", "/tutor"])
def session(request, monkeypatch):
    state = SimpleNamespace(path=request.param, history=[], records=[], checks=[])
    monkeypatch.setattr(lifecycle, "_RID_ACTIVE", set())
    monkeypatch.setattr(lifecycle, "_RID_DONE", {})
    monkeypatch.setattr(lifecycle, "_STOPPED", set())
    monkeypatch.setattr(chat, "_STOPPED", lifecycle._STOPPED)
    monkeypatch.setattr("session_store.legacy_owner", lambda: 7)
    monkeypatch.setattr(main.auth, "user_from_request", lambda _: {"id": 7})
    monkeypatch.setattr(chat, "langsmith_tracing_on", lambda: False)
    monkeypatch.setattr(lifecycle, "get", lambda _: [])
    monkeypatch.setattr(lifecycle, "session_exists", lambda sid: sid == "session")
    monkeypatch.setattr(lifecycle.metrics, "record_request", lambda **kw: state.records.append(kw))

    def append(sid, role, text, doc_id, **kwargs):
        state.history.append((sid, role, text, kwargs.get("meta")))

    def allow(identity):
        state.checks.append(identity)
        return True, {}

    monkeypatch.setattr(lifecycle, "append", append)
    monkeypatch.setattr(lifecycle.rate_limit, "check", allow)
    return state


@pytest.fixture
def stream(session, monkeypatch):
    state = session

    def token(piece):
        return (True, "", piece) if state.path == "/ask" else {"type": "token", "text": piece}

    state.token = token
    state.chunks = lambda: iter([token("start"), token("end")])
    monkeypatch.setattr(chat, "begin_ask", lambda *a, **kw: ([], state.chunks(), {}))
    monkeypatch.setattr(chat, "stream_tutor", lambda *a, **kw: state.chunks())
    return state


@pytest.fixture
def model(session, monkeypatch):
    def output(*args, **kwargs):
        for text in session.pieces():
            token = SimpleNamespace(content=text, reasoning_content=None)
            if session.path == "/ask":
                yield SimpleNamespace(choices=[SimpleNamespace(delta=token)])
            else:
                yield {"type": "messages", "data": (token, {"langgraph_node": "model"})}

    hit = {"id": "fragment", "doc_id": "doc", "page": 1, "text": "context"}
    monkeypatch.setattr(pipeline, "retrieve", lambda *a, **kw: [hit])
    monkeypatch.setattr(expand_hits, "load_chunks", lambda: [hit])
    monkeypatch.setattr(gateway, "chat", output)
    monkeypatch.setattr(tutor_agent, "load_chunks", lambda: [hit])
    monkeypatch.setattr(tutor_agent, "ensure_indexed", lambda _: None)
    monkeypatch.setattr(tutor_agent, "ensure_bm25", lambda _: None)
    monkeypatch.setattr(tutor_agent, "_llm", object)
    monkeypatch.setattr(tutor_agent, "create_agent", lambda *a, **kw: SimpleNamespace(stream=output))
    return session


async def exchange(path, *, problem="question", on_frame=None, spec="2.3", on_disconnect=None):
    scope = {
        "type": "http", "asgi": {"version": "3.0", "spec_version": spec},
        "method": "GET", "path": path, "headers": [],
        "query_string": urlencode({"problem": problem, "session_id": "session", "rid": "run"}).encode(),
    }
    frames = []
    disconnect = asyncio.Event()
    requested = False

    async def receive():
        nonlocal requested
        if not requested:
            requested = True
            return {"type": "http.request", "body": b"", "more_body": False}
        await disconnect.wait()
        if on_disconnect:
            asyncio.get_running_loop().call_soon(on_disconnect)
        return {"type": "http.disconnect"}

    async def send(message):
        if message["type"] == "http.response.start":
            assert message["status"] == 200
            assert dict(message["headers"])[b"content-type"].startswith(b"text/event-stream")
        elif message["body"]:
            fields = dict(line.split(": ", 1) for line in message["body"].decode().splitlines() if line)
            frames.append((fields["event"], fields["data"]))
            if on_frame:
                await on_frame(fields["event"], disconnect)

    async with asyncio.timeout(8):
        await main.app(scope, receive, send)
    return frames


@pytest.mark.parametrize("spec", ["2.3", "2.4"])
@pytest.mark.parametrize("order", ["disconnect_first", "success_first", "more_tokens", "upstream_error"])
async def test_model_completion_order(model, spec, order, monkeypatch):
    loop = asyncio.get_running_loop()
    waiting, recorded = asyncio.Event(), asyncio.Event()
    release = Event()
    timeline = []

    def pieces():
        yield "A"
        loop.call_soon_threadsafe(waiting.set)
        if not release.wait(timeout=5):
            timeline.append("timeout")
        timeline.append("resume")
        if order == "more_tokens":
            yield "B"
            yield "C"
        if order == "upstream_error":
            raise RuntimeError("upstream closed")

    def record(**kw):
        model.records.append(kw)
        timeline.append(kw["outcome"])
        loop.call_soon_threadsafe(recorded.set)

    def disconnected():
        timeline.append("disconnect")
        release.set()

    async def on_frame(event, disconnect):
        if event != "token":
            return
        await waiting.wait()
        assert lifecycle._RID_ACTIVE == {"run"}
        assert [row[1] for row in model.history] == ["user"]
        assert not model.records
        timeline.append("token")
        if order == "success_first":
            release.set()
            await recorded.wait()
            assert model.history[1][2] == "A"
        if spec == "2.4":
            loop.call_soon(disconnected)
            raise OSError("transport closed")
        disconnect.set()

    model.pieces = pieces
    monkeypatch.setattr(lifecycle.metrics, "record_request", record)
    failed = False
    try:
        await exchange(model.path, on_frame=on_frame, spec=spec, on_disconnect=disconnected)
    except* ClientDisconnect:
        failed = True
    finally:
        release.set()
    assert failed == (spec == "2.4")
    assert not lifecycle._RID_ACTIVE
    assert set(lifecycle._RID_DONE) == {"run"}
    assert [row[1] for row in model.history] == ["user", "assistant"]
    assistant = model.history[1]
    if order == "success_first":
        assert timeline == ["token", "resume", "ok", "disconnect"]
        assert assistant[2] == "A"
        assert assistant[3] == {"cite_ok": True, "unknown": 0}
    else:
        assert timeline == ["token", "disconnect", "resume", "aborted"], (timeline, assistant)
        if order == "more_tokens":
            assert assistant[2].startswith("A")
            assert assistant[2].endswith("（本轮已中断）")
        else:
            assert assistant[2] == "A\n\n（本轮已中断）"
        assert assistant[3] == {"interrupted": True}
    snapshot = model.history.copy(), model.records.copy(), lifecycle._RID_DONE.copy()
    assert await exchange(model.path) == [("done", "duplicate")]
    assert model.checks == ["user:7"]
    assert (model.history, model.records, lifecycle._RID_DONE) == snapshot
    assert not lifecycle._RID_ACTIVE


@pytest.mark.parametrize("cut", ["first", "token", "send_error"])
async def test_disconnect_closes_before_return_and_rejects_reconnect(stream, cut):
    loop = asyncio.get_running_loop()
    pending = asyncio.Event()
    release = Event()
    resumed = Event()
    sent = []

    def chunks():
        if cut != "first":
            yield stream.token("start")
        loop.call_soon_threadsafe(pending.set)
        if release.wait(timeout=5):
            resumed.set()
        for _ in range(64):
            yield stream.token("more")

    async def cut_stream(event, disconnect):
        sent.append(event)
        if cut != "first" and event != "token":
            return
        await pending.wait()
        assert lifecycle._RID_ACTIVE == {"run"}
        if cut == "send_error":
            loop.call_soon(release.set)
            raise OSError("transport closed")
        disconnect.set()
        try:
            await asyncio.Future()
        finally:
            release.set()

    stream.chunks = chunks
    failed = False
    try:
        await exchange(stream.path, on_frame=cut_stream, spec="2.4" if cut == "send_error" else "2.3")
    except* ClientDisconnect:
        failed = True
    finally:
        release.set()
    snapshot = (
        [row[1] for row in stream.history], set(lifecycle._RID_ACTIVE), set(lifecycle._RID_DONE),
        [record["outcome"] for record in stream.records],
    )
    assert snapshot == (["user", "assistant"], set(), {"run"}, ["aborted"])
    assert failed == (cut == "send_error")
    assert resumed.is_set()
    if cut == "first":
        assert sent == (["sources"] if stream.path == "/ask" else ["phase"])
    else:
        assert sent[-1] == "token"
    user, assistant = stream.history
    assert user == ("session", "user", "question", None)
    assert assistant[:2] == ("session", "assistant")
    assert assistant[2].endswith("（本轮已中断）")
    assert assistant[3] == {"interrupted": True}
    assert stream.records[0]["endpoint"] == stream.path[1:]
    if cut != "first":
        assert assistant[2].startswith("start")
        assert stream.records[0]["first_token_ms"] is not None
    assert await exchange(stream.path) == [("done", "duplicate")]
    assert stream.checks == ["user:7"]
    assert len(stream.history) == 2
    assert len(stream.records) == 1


async def test_blank_then_limited_then_success_with_same_rid(stream, monkeypatch):
    assert await exchange(stream.path, problem=" ") == [("token", "请先写一个问题。"), ("done", "ok")]
    assert stream.checks == []
    with monkeypatch.context() as denied:
        denied.setattr(lifecycle.rate_limit, "check", lambda _: (False, {"retry_after": 1}))
        limited = await exchange(stream.path)
    assert [event for event, _ in limited] == ["rate_limited", "done"]
    assert limited[-1][1] == "rate_limited"
    assert not lifecycle._RID_ACTIVE
    assert not lifecycle._RID_DONE
    assert not stream.history
    assert not stream.records

    frames = await exchange(stream.path)
    prefix = ["sources", "phase"] if stream.path == "/ask" else ["phase"]
    assert [event for event, _ in frames] == [*prefix, "phase", "token", "token", "done"]
    assert frames[-3:] == [("token", "start"), ("token", "end"), ("done", "ok")]
    assert [row[1:3] for row in stream.history] == [("user", "question"), ("assistant", "startend")]
    assert [record["outcome"] for record in stream.records] == ["ok"]
    assert not lifecycle._RID_ACTIVE
    assert set(lifecycle._RID_DONE) == {"run"}


async def test_concurrent_duplicate_does_not_release_owner(stream):
    first = asyncio.Event()
    resume = Event()
    loop = asyncio.get_running_loop()

    def chunks():
        yield stream.token("start")
        loop.call_soon_threadsafe(first.set)
        if resume.wait(timeout=5):
            yield stream.token("end")

    stream.chunks = chunks
    async with asyncio.TaskGroup() as group:
        owner = group.create_task(exchange(stream.path))
        try:
            await asyncio.wait_for(first.wait(), timeout=4)
            assert await exchange(stream.path) == [("done", "duplicate")]
            assert lifecycle._RID_ACTIVE == {"run"}
            assert not lifecycle._RID_DONE
            assert not stream.records
            assert stream.checks == ["user:7"]
        finally:
            resume.set()
    assert owner.result()[-2:] == [("token", "end"), ("done", "ok")]
    assert not lifecycle._RID_ACTIVE
    assert len(stream.history) == 2
    assert [record["outcome"] for record in stream.records] == ["ok"]


@pytest.mark.parametrize("stop", [True, False])
def test_direct_generator_stop_or_repeated_close(stream, stop):
    route = chat.ask_api if stream.path == "/ask" else chat.tutor_api
    request = SimpleNamespace(state=SimpleNamespace(user={"id": 7}))
    events = route(request, "question", session_id="session", rid="run")
    assert next(events).event == ("sources" if stream.path == "/ask" else "phase")
    if stop:
        chat.sessions_stop_api("session")
        assert list(events)[-1].raw_data == "stopped"
    events.close()
    events.close()
    assert [row[1] for row in stream.history] == ["user", "assistant"]
    assert stream.history[1][2] == ("（已停止）" if stop else "（本轮已中断）")
    assert [record["outcome"] for record in stream.records] == ["aborted"]
    assert not lifecycle._RID_ACTIVE
    assert set(lifecycle._RID_DONE) == {"run"}
