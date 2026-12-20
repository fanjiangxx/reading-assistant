import asyncio
import json
import time
from contextlib import nullcontext
from threading import Event
from types import SimpleNamespace
from urllib.parse import urlencode

import pytest

import main
import session_store
import stream_lifecycle as life
from routers import chat, sessions


async def request(path, query, token=None, method="GET", on_send=None, spec="2.3"):
    scope = dict(
        type="http",
        method=method,
        path=path,
        headers=[],
        asgi=dict(version="3.0", spec_version=spec),
        query_string=urlencode(query).encode(),
    )
    chunks, frames = [], []
    received = False

    async def receive():
        nonlocal received
        if received:
            await asyncio.Future()
        received = True
        return dict(type="http.request", body=b"", more_body=False)

    async def send(msg):
        if on_send:
            await on_send(msg)
        if msg["type"] == "http.response.start":
            assert msg["status"] == 200, (path, msg["status"])
        elif msg["body"]:
            chunks.append(msg["body"])
            if token:
                fields = dict(
                    line.split(": ", 1)
                    for line in chunks[-1].decode().splitlines()
                    if line
                )
                frames.append((fields["event"], fields["data"]))
                if fields["event"] == "token":
                    token.set()

    async with asyncio.timeout(6):
        await main.app(scope, receive, send)
    return frames if token else json.loads(b"".join(chunks))


def values(history):
    return [row["content"].replace(chr(10), "") for row in history]


def install_memory_store(mp, note):
    mp.setattr(session_store, "_sessions", {})
    mp.setattr(session_store, "_mem_meta", {})
    mp.setattr(session_store, "cursor", nullcontext)
    mp.setattr(
        session_store,
        "cache",
        SimpleNamespace(
            get_json=lambda _: None, delete=lambda _: None, bump=lambda _: None
        ),
    )
    mp.setattr(sessions, "load_chunks", lambda: [])
    raw_append = session_store._append_memory

    def append(sid, role, text, *args):
        raw_append(sid, role, text, *args)
        note("write", sid, role, text.replace(chr(10), ""))

    mp.setattr(session_store, "_append_memory", append)


def prepare(mp, variant):
    loop = asyncio.get_running_loop()
    start = time.monotonic_ns()
    timeline = []
    gates = {
        k: SimpleNamespace(
            parked=asyncio.Event(), token=asyncio.Event(), release=Event()
        )
        for k in "AB"
    }
    ids = {"A": "rA", "B": "rB"}
    if variant == "legacy_norid":
        ids["A"] = ""
    sids = {"A": "S", "B": "T" if variant in {"cross", "cross_stop"} else "S"}
    records, seen, timeouts = [], {}, []

    def note(event, *data):
        timeline.append([int((time.monotonic_ns() - start) / 1000), event, *data])

    mp.setattr(life, "_RID_ACTIVE", set())
    mp.setattr(life, "_RID_DONE", {})
    mp.setattr(life, "_RID_RESULT", {}, raising=False)
    mp.setattr(life, "_LIVE", {}, raising=False)
    mp.setattr(life, "_STOPPED", set())
    mp.setattr(chat, "_STOPPED", life._STOPPED)
    mp.setattr(session_store, "legacy_owner", lambda: 7)
    mp.setattr(main.auth, "user_from_request", lambda req: {"id": 7})
    mp.setattr(chat, "langsmith_tracing_on", lambda: False)
    mp.setattr(life.rate_limit, "check", lambda _: (True, {}))
    mp.setattr(
        life.metrics, "record_request", lambda **kw: records.append(kw["outcome"])
    )
    install_memory_store(mp, note)

    def chunks(key, route, history):
        seen[key] = values(history)
        note("upstream", key, seen[key])

        def piece(suffix):
            data = key + suffix
            return (
                (True, "", data) if route == "/ask" else dict(type="token", text=data)
            )

        if key != "A" or variant != "early":
            yield piece("1")
        loop.call_soon_threadsafe(gates[key].parked.set)
        if not gates[key].release.wait(8):
            timeouts.append(key)
            return
        note("resume", key)
        if key == "A" and variant == "last":
            return
        if key == "A" and variant == "late_error":
            raise RuntimeError("cancelled upstream")
        yield piece("2")

    mp.setattr(
        chat, "begin_ask", lambda q, **kw: ([], chunks(q, "/ask", kw["history"]), {})
    )
    mp.setattr(chat, "stream_tutor", lambda q, **kw: chunks(q, "/tutor", kw["history"]))

    return gates, ids, sids, records, seen, timeouts, timeline, note


async def stop(variant, note, late=False):
    query = dict(session_id="S")
    if not variant.startswith("legacy"):
        query["rid"] = "rA"
    path = "/stop" if variant == "legacy_alias" else "/sessions/stop"
    note("late" if late else "stop", path, query)
    result = await request(path, query, method="POST")
    note("ack", result)
    assert result.get("ok") is True


async def read(note, sid="S"):
    payload = await request("/sessions/messages", dict(session_id=sid, doc_id="D"))
    assert payload["ok"] is True
    history = values(payload["messages"])
    assert history == values(session_store.messages(sid))
    note("read", sid, history)
    return history


async def exercise(mp, first, second, variant):
    gates, ids, sids, records, seen, timeouts, timeline, note = prepare(mp, variant)

    async def run(key):
        route = first if key == "A" else second
        params = dict(problem=key, session_id=sids[key], doc_id="D")
        if ids[key]:
            params["rid"] = ids[key]
        note("GET", route, sids[key], ids[key])
        return await request(route, params, gates[key].token)

    async def arrived(key):
        await gates[key].parked.wait()
        if key != "A" or variant != "early":
            await gates[key].token.wait()
        note("token+park", key)

    has_b = variant != "last" and not variant.startswith("legacy")
    async with asyncio.timeout(6), asyncio.TaskGroup() as jobs:
        try:
            a = jobs.create_task(run("A"))
            await arrived("A")
            if variant == "committed":
                gates["A"].release.set()
                await a
            if variant != "cross":
                await stop(variant, note)
            ack = await read(note)
            ack_metrics = records.copy()
            ack_meta = [
                m["meta"]
                for m in session_store.messages("S")
                if m["role"] == "assistant"
            ]
            ack_active = sorted(life._RID_ACTIVE)
            ack_done = sorted(life._RID_DONE)
            if has_b:
                b = jobs.create_task(run("B"))
                await arrived("B")
                if variant == "stale":
                    await stop(variant, note, late=True)
                gates["B"].release.set()
                await b
                after_b = await read(note, sids["B"])
            gates["A"].release.set()
            await a
        finally:
            for gate in gates.values():
                gate.release.set()
    final = await read(note)
    endings = [a.result()[-1][1]]
    if has_b:
        endings.append(b.result()[-1][1])
    assert not timeouts
    assert not life._RID_ACTIVE
    assert set(life._RID_DONE) == {ids[k] for k in seen if ids[k]}
    assert len(records) == len(seen)
    return dict(
        case=[first, second, variant],
        ack=ack,
        b_history=seen.get("B"),
        after_b=after_b if has_b else None,
        final=final,
        done=endings,
        ack_metrics=ack_metrics,
        ack_meta=ack_meta,
        ack_active=ack_active,
        ack_done=ack_done,
        metrics=records,
        stops=sorted(life._STOPPED),
        events=timeline,
    )


def matrix():
    for first in ("/ask", "/tutor"):
        for variant in (
            "swap",
            "stale",
            "early",
            "late_error",
            "last",
            "cross",
            "cross_stop",
            "legacy_alias",
            "legacy_session",
            "legacy_norid",
            "committed",
        ):
            yield first, first, variant
        for variant in ("swap", "stale"):
            second = "/tutor" if first == "/ask" else "/ask"
            yield first, second, variant


def verify(row):
    first, second, variant = row["case"]
    stopped = ["A", "A1（已停止）"]
    normal = ["A", "A1A2"]
    completed = ["B", "B1B2"]
    if variant == "early":
        stopped = ["A", "（已停止）"]
    if variant in ("swap", "stale", "early", "late_error"):
        assert row["b_history"] == stopped, "B read an unsealed turn"
        assert row["after_b"] == [*stopped, *completed], "B did not complete normally"
        assert row["final"] == row["after_b"], "late A mutated history"
        assert row["done"] == ["stopped", "ok"]
    elif variant in ("cross", "cross_stop"):
        assert row["b_history"] == []
        assert row["after_b"] == completed
        assert row["final"] == (normal if variant == "cross" else stopped)
        assert row["done"] == ["ok" if variant == "cross" else "stopped", "ok"]
    elif variant == "committed":
        assert row["b_history"] == normal
        assert row["final"] == [*normal, *completed]
        assert row["done"] == ["ok", "ok"]
    else:
        assert row["final"] == stopped
        assert row["done"] == ["stopped"]
    assert not row["stops"]


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.mark.anyio
@pytest.mark.parametrize(("first", "second", "variant"), list(matrix()))
async def test_stop_then_resend(monkeypatch, first, second, variant):
    row = await exercise(monkeypatch, first, second, variant)
    verify(row)


@pytest.mark.anyio
@pytest.mark.parametrize("path", ["/ask", "/tutor"])
@pytest.mark.parametrize(
    "variant",
    ["early", "last", "legacy_session", "legacy_alias", "legacy_norid", "cross_stop"],
)
async def test_sealed_before_ack(monkeypatch, path, variant):
    row = await exercise(monkeypatch, path, path, variant)
    stopped = ["A", "（已停止）" if variant == "early" else "A1（已停止）"]
    assert row["ack"] == stopped
    assert row["ack_meta"] == [{"stopped": True}]
    assert row["ack_metrics"] == ["aborted"]
    assert row["ack_active"] == []
    assert row["ack_done"] == ([] if variant == "legacy_norid" else ["rA"])


@pytest.mark.anyio
@pytest.mark.parametrize("path", ["/ask", "/tutor"])
async def test_no_fallback_to_another_request(monkeypatch, path):
    gates, ids, _, records, _, timeouts, _, _ = prepare(monkeypatch, "ambiguous")
    async with asyncio.timeout(6), asyncio.TaskGroup() as jobs:
        tasks = {}
        try:
            for key, gate in gates.items():
                params = dict(problem=key, session_id="S", rid=ids[key])
                tasks[key] = jobs.create_task(request(path, params, gate.token))
                await asyncio.gather(gate.token.wait(), gate.parked.wait())
            for sid, rid in (("S", ""), ("T", "rB"), ("S", "unknown")):
                await request("/stop", dict(session_id=sid, rid=rid), method="POST")
            gates["B"].release.set()
            await tasks["B"]
            assert tasks["B"].result()[-1] == ("done", "ok")
            await request("/stop", dict(session_id="S", rid="rB"), method="POST")
        finally:
            for gate in gates.values():
                gate.release.set()
    assert tasks["A"].result()[-1] == ("done", "ok")
    assert records == ["ok", "ok"]
    assert not timeouts
    assert not life._RID_ACTIVE


@pytest.mark.anyio
@pytest.mark.parametrize("path", ["/ask", "/tutor"])
async def test_stop_waits_for_storage_but_other_sessions_can_finish(monkeypatch, path):
    gates, _, _, _, _, timeouts, _, _ = prepare(monkeypatch, "cross_stop")
    loop = asyncio.get_running_loop()
    writing, commit = asyncio.Event(), Event()
    append = session_store._append_memory

    def slow_append(sid, role, text, *args):
        if (sid, role) == ("S", "assistant"):
            loop.call_soon_threadsafe(writing.set)
            if not commit.wait(8):
                timeouts.append("storage")
        append(sid, role, text, *args)

    monkeypatch.setattr(session_store, "_append_memory", slow_append)
    async with asyncio.timeout(6), asyncio.TaskGroup() as jobs:
        try:
            params = dict(problem="A", session_id="S", rid="rA")
            jobs.create_task(request(path, params, gates["A"].token))
            await asyncio.gather(gates["A"].token.wait(), gates["A"].parked.wait())
            pending = jobs.create_task(request("/stop", params, method="POST"))
            await asyncio.wait(
                {pending, jobs.create_task(writing.wait())},
                return_when=asyncio.FIRST_COMPLETED,
            )
            assert not pending.done()
            gates["B"].release.set()
            other = dict(problem="B", session_id="T", rid="rB")
            assert (await request(path, other, gates["B"].token))[-1] == ("done", "ok")
            commit.set()
            assert (await pending)["ok"] is True
        finally:
            commit.set()
            for gate in gates.values():
                gate.release.set()
    assert not timeouts
    assert values(session_store.messages("S")) == ["A", "A1（已停止）"]
    assert values(session_store.messages("T")) == ["B", "B1B2"]
