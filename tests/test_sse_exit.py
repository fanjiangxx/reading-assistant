"""Exercise the registered response boundary without a server or a real model."""

import asyncio
import inspect
from threading import Event

import anyio
import pytest
from fastapi import FastAPI
from fastapi.responses import EventSourceResponse
from fastapi.sse import KEEPALIVE_COMMENT, ServerSentEvent
from pydantic import BaseModel
from starlette.requests import ClientDisconnect

from routers import chat

pytestmark = pytest.mark.anyio
ROUTES = ("/ask", "/tutor", "/ask/evidence")


@pytest.fixture
def anyio_backend():
    return "asyncio"


def response_type(path="/ask"):
    return next(route.response_class for route in chat._streams.routes if route.path == path)


def application(cls, script):
    app = FastAPI()

    @app.get("/events", response_class=cls)
    def endpoint():
        yield from script()

    return app


async def exchange(app, spec, receive, send):
    scope = dict(type="http", asgi={"spec_version": spec}, method="GET", path="/events", headers=[], query_string=b"")
    async with asyncio.timeout(5):
        await app(scope, receive, send)


async def idle():
    await asyncio.Future()


async def capture(cls, script):
    events = []

    async def send(message):
        events.append(message)

    await exchange(application(cls, script), "2.4", idle, send)
    return events


class Payload(BaseModel):
    value: str


def frames():
    yield ServerSentEvent(event="phase", data={"state": "已读", "count": 0})
    yield ServerSentEvent(event="token", raw_data="e\u0301🧪\r\n行\n\n", comment="一\n二", id="x", retry=1000)
    yield ServerSentEvent(event="sources", data=Payload(value="例"))
    yield ServerSentEvent(event="step", data="")
    yield ServerSentEvent(comment="idle")
    yield ServerSentEvent(event="done", raw_data="ok")


@pytest.mark.parametrize("path", ROUTES)
async def test_wire_and_schema(path):
    cls = response_type(path)
    assert cls is response_type()
    assert await capture(cls, frames) == await capture(EventSourceResponse, frames)
    route = next(r for r in chat._streams.routes if r.path == path)
    assert inspect.isgeneratorfunction(route.endpoint)
    app, reference = FastAPI(), FastAPI()
    app.include_router(chat._streams)
    reference.add_api_route(path, route.endpoint, methods=list(route.methods), response_class=EventSourceResponse)
    assert app.openapi()["paths"][path] == reference.openapi()["paths"][path]


def leaves(error):
    if isinstance(error, BaseExceptionGroup):
        return [e for exc in error.exceptions for e in leaves(exc)]
    return [error]


@pytest.mark.parametrize("spec", ["2.3", "2.4"])
@pytest.mark.parametrize("kind", ["broken", "value", "os", "mixed"])
async def test_application_failure_keeps_identity(spec, kind):
    errors = {
        "broken": anyio.BrokenResourceError("from generator"),
        "value": ValueError("from generator"),
        "os": OSError("from generator"),
        "mixed": ExceptionGroup("generator", [anyio.BrokenResourceError(), ValueError()]),
    }
    problem = errors[kind]
    calls = []

    def produce():
        calls.append("started")
        yield ServerSentEvent(event="token", raw_data="a")
        raise problem

    async def send(message):
        pass

    with pytest.raises((ExceptionGroup, type(problem))) as failure:
        await exchange(application(response_type(), produce), spec, idle, send)
    assert leaves(failure.value) == leaves(problem)
    assert calls == ["started"]


@pytest.mark.parametrize("spec", ["2.3", "2.4"])
async def test_teardown_at_backpressure(spec):
    loop = asyncio.get_running_loop()
    disconnect, waiting = asyncio.Event(), asyncio.Event()
    tasks = asyncio.all_tasks()
    closed, seen = [], []

    def produce():
        try:
            for n in range(12):
                seen.append(n)
                if n == 4:
                    loop.call_soon_threadsafe(waiting.set)
                yield ServerSentEvent(event="token", raw_data=str(n))
        finally:
            closed.append(True)

    async def receive():
        await disconnect.wait()
        return {"type": "http.disconnect"}

    async def send(message):
        if message.get("body"):
            await waiting.wait()
            await anyio.wait_all_tasks_blocked()
            assert seen == list(range(5))
            if spec == "2.4":
                raise OSError("transport closed")
            disconnect.set()
            await asyncio.Future()

    app = application(response_type(), produce)
    if spec == "2.4":
        with pytest.raises((ExceptionGroup, ClientDisconnect)) as failure:
            await exchange(app, spec, receive, send)
        assert [type(e) for e in leaves(failure.value)] == [ClientDisconnect]
    else:
        await exchange(app, spec, receive, send)
    assert closed == [True]
    assert seen == list(range(5))
    assert not asyncio.all_tasks() - tasks


async def test_keepalive_does_not_cancel_pending_next(monkeypatch):
    cls = response_type()
    assert cls.heartbeat == 15.0
    monkeypatch.setattr(cls, "heartbeat", 0.025)
    ready = Event()
    calls, sent = [], []

    def delayed():
        calls.append(1)
        assert ready.wait(3)
        yield ServerSentEvent(event="done", raw_data="ok")

    async def send(message):
        if data := message.get("body"):
            sent.append(data)
            if data == KEEPALIVE_COMMENT:
                ready.set()

    await exchange(application(cls, delayed), "2.4", idle, send)
    assert calls == [1]
    assert sent[:-1]
    assert all(chunk == KEEPALIVE_COMMENT for chunk in sent[:-1])
    assert sent[-1] == b"event: done\ndata: ok\n\n"
