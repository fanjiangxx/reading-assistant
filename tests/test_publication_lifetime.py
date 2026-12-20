"""Pause real HTTP handoffs and verify what was actually sent and committed."""

import json
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from uuid import uuid4

import httpx
import pytest
from test_service_chain import authenticated as authenticated
from test_service_chain import catalog as catalog
from test_service_chain import desk as desk
from test_service_chain import (
    directory,
    graph,
    headers,
    history,
    question,
    read,
    review,
    sample,
    session,
    submit,
)
from test_service_chain import media as media
from test_service_chain import offline as offline
from test_service_chain import shared_thread as shared_thread

import gateway
import metrics
import stream_lifecycle
from routers import chat


class Gate:
    def __init__(self):
        self.entered = Event()
        self.release = Event()
        self.packets = []

    def pause(self):
        if not self.entered.is_set():
            self.entered.set()
            assert self.release.wait(15)

    def install(self, patch, point):
        sources, get = chat._ask_sources, gateway._get_client
        send, save = httpx.MockTransport.handle_request, stream_lifecycle.append
        sdk = get()

        def made(*args):
            for event in sources(*args):
                if event.event == "sources":
                    self.pause()
                yield event

        def prepared():
            self.pause()
            return get()

        def before_append(*args, **kwargs):
            if args[1] == "assistant" and point == "save":
                self.pause()
            result = save(*args, **kwargs)
            if args[1] == "assistant" and point == "committed":
                self.pause()
            return result

        def transmit(client, req):
            if req.url.host != "model.invalid":
                return send(client, req)
            self.packets.append(req.content)
            if point == "retry" and len(self.packets) == 1:
                self.pause()
                return httpx.Response(503, headers={"retry-after-ms": "1"})
            if point == "failure":
                self.pause()
                raise httpx.ReadError("synthetic")
            result = send(client, req)
            if point == "second":
                frame = result.text.split("\n\n")[0]
                tail = frame.replace(json.dumps("这是观察记录")[1:-1], "延迟交付")
                return httpx.Response(200, text=f"{frame}\n\n{tail}\n\ndata: [DONE]\n\n",
                                      headers={"Content-Type": "text/event-stream"})
            if point == "response":
                self.pause()
            return result

        if point == "second":
            original = stream_lifecycle.RunLease.accept

            def accept(lease, fragment, **kwargs):
                result = original(lease, fragment, **kwargs)
                if "延迟交付" in fragment:
                    self.pause()
                return result

            patch.setattr(stream_lifecycle.RunLease, "accept", accept)
        if point == "source":
            patch.setattr(chat, "_ask_sources", made)
        if point == "prepare":
            patch.setattr(gateway, "_get_client", prepared)
        if point == "send":
            sdk._client.event_hooks["request"].append(lambda request: self.pause())
        if point in {"save", "committed"}:
            patch.setattr(stream_lifecycle, "append", before_append)
        if point == "retry":
            patch.setattr(sdk, "max_retries", 1)
        patch.setattr(httpx.MockTransport, "handle_request", transmit)

    def run(self, ask, interrupt):
        with ThreadPoolExecutor(1) as pool:
            task = pool.submit(ask)
            try:
                assert self.entered.wait(10)
                interrupt()
            finally:
                self.release.set()
            return task.result(timeout=15)


def prepare_case(c, route, name="harbor.txt"):
    api = c.api
    data, marker = sample(name, 1)
    submit(api, data, name)
    token = directory(api)[name]
    ref = session(api, name)
    rid = uuid4().hex
    if route == "review":
        parent = graph(api, ref, question(api, ref))

        def ask():
            return review(api, ref, parent, marker)
    else:
        def ask():
            return api.get("/ask", params=dict(**ref, rid=rid, problem="晨间观察的记载？"))
    metrics.reset()
    return ask, ref, rid, token


def change(c, ref, token, mode):
    api, name = c.api, ref["doc_id"]
    if mode == "revoke":
        c.deny.add((7, "books"))
        expected = 403
    elif mode == "update":
        submit(api, sample(name, 2)[0], name, token)
        expected = 409
    elif mode == "missing":
        head = next(h for h in c.store.db.snapshot().live if h.request.doc_id == name)
        medium = c.store.files
        medium.files = {p: v for p, v in medium.files.items() if head.generation not in p.parts}
        expected = 503
    else:
        c.fail = "before"
        expected = 503
    assert read(api, "text", name, token).status_code == expected


def assert_rejected(c, ref, result, packets, expected, *, stopped=False):
    rows = history(c.api, ref)
    q, a = rows[-2:]
    stat = metrics.snapshot()
    print("HANDOFF", result.status_code, "sources", result.text.count("event: sources"),
          "packets", [len(buf) for buf in packets], "messages", len(rows),
          "hits", len(a["hits"]), "graph", "evidence_v1" in a["meta"], "stats", stat["llm"]["calls"])
    assert len(packets) == expected
    assert stat["llm"]["calls"] == int(expected > 0)
    assert result.status_code == 200
    assert "event: evidence" not in result.text
    assert "data: ok" not in result.text
    assert "data: " + ("stopped" if stopped else "error") in result.text
    assert q["role"] == "user"
    assert q["content"]
    assert a["role"] == "assistant"
    assert q["meta"]["question_id"] == a["meta"]["question_id"]
    assert not a["hits"]
    assert "evidence_v1" not in a["meta"]
    assert "这是观察记录" not in a["content"]
    assert a["meta"]["stopped" if stopped else "interrupted"]
    assert not stat["requests"]["outcomes"].get("ok")


@pytest.mark.parametrize("route", ["ask", "review"])
@pytest.mark.parametrize("mode", ["update", "revoke"])
@pytest.mark.parametrize("point", ["source", "prepare", "send", "retry", "response", "save"])
def test_lifetime(media, monkeypatch, route, mode, point):
    ask, ref, _, token = prepare_case(media, route)
    gate = Gate()
    gate.install(monkeypatch, point)
    response = gate.run(ask, lambda: change(media, ref, token, mode))
    if point == "source":
        assert "event: sources" not in response.text
    n = int(point in {"retry", "response", "save"})
    assert_rejected(media, ref, response, gate.packets, n)
    assert len(history(media.api, ref)) == (4 if route == "review" else 2)
    if point == "response":
        assert "这是观察记录" not in response.text


@pytest.mark.parametrize("mode", ["missing", "unknown"])
def test_unavailable_after_prompt(media, monkeypatch, mode):
    ask, ref, _, token = prepare_case(media, "ask", "shoal.pdf")
    gate = Gate()
    gate.install(monkeypatch, "prepare")
    response = gate.run(ask, lambda: change(media, ref, token, mode))
    assert_rejected(media, ref, response, gate.packets, 0)


@pytest.mark.parametrize("point", ["prepare", "response", "failure"])
def test_terminal_cleanup(media, monkeypatch, point):
    ask, ref, rid, token = prepare_case(media, "ask")
    gate = Gate()
    gate.install(monkeypatch, point)

    def interrupt():
        change(media, ref, token, "revoke")
        if point != "failure":
            stopped = media.api.post("/stop", params={"session_id": ref["session_id"], "rid": rid})
            assert stopped.json()["status"] == "stopped"

    response = gate.run(ask, interrupt)
    assert_rejected(media, ref, response, gate.packets, int(point != "prepare"), stopped=point != "failure")


@pytest.mark.parametrize("point", ["prepare", "retry", "save"])
def test_stable_dispatch(media, monkeypatch, point):
    ask, ref, _, _ = prepare_case(media, "ask")
    gate = Gate()
    gate.install(monkeypatch, point)
    result = gate.run(ask, lambda: None)
    graph(media.api, ref, result)
    assert len(gate.packets) == (2 if point == "retry" else 1)
    assert len(set(gate.packets)) == 1
    assert metrics.snapshot()["llm"]["calls"] == 1


def test_one_client_two_users(media, monkeypatch):
    api = media.api
    ask, ref, _, token = prepare_case(media, "ask")
    gate = Gate()
    gate.install(monkeypatch, "prepare")

    def interrupt():
        change(media, ref, token, "revoke")
        other = api.get("/ask", params=dict(problem="晨间观察", doc_id=ref["doc_id"]), headers=headers(8))
        assert "data: error" in other.text
        assert "event: sources" not in other.text

    result = gate.run(ask, interrupt)
    assert "data: error" in result.text
    assert not gate.packets
    assert not history(api, ref)[-1]["hits"]
    assert metrics.snapshot()["llm"]["calls"] == 0


@pytest.mark.parametrize("route", ["ask", "review"])
def test_committed_before_change(media, monkeypatch, route):
    ask, ref, _, token = prepare_case(media, route)
    gate = Gate()
    gate.install(monkeypatch, "committed")
    response = gate.run(ask, lambda: change(media, ref, token, "update"))
    assert len(gate.packets) == 1
    rows = history(media.api, ref)
    assert len(rows) == (4 if route == "review" else 2)
    proof = rows[-1]["meta"]["evidence_v1"]
    assert proof["publication_versions"] == {ref["doc_id"]: token}
    assert "event: evidence" not in response.text
    assert "data: error" in response.text
    assert review(media.api, ref, proof, sample(ref["doc_id"], 1)[1]).status_code == 409
    assert len(gate.packets) == 1


@pytest.mark.parametrize("mode", ["revoke", "update"])
def test_second_answer_piece(media, monkeypatch, mode):
    ask, ref, _, token = prepare_case(media, "ask")
    gate = Gate()
    gate.install(monkeypatch, "second")
    response = gate.run(ask, lambda: change(media, ref, token, mode))
    assert "这是观察记录" in response.text
    assert "延迟交付" not in response.text
    assert_rejected(media, ref, response, gate.packets, 1)


def test_uncertain_authority_does_not_recover_mid_dispatch(media, monkeypatch):
    ask, ref, _, token = prepare_case(media, "ask")
    gate = Gate()
    gate.install(monkeypatch, "retry")
    response = gate.run(ask, lambda: change(media, ref, token, "unknown"))
    media.fail = ""
    assert_rejected(media, ref, response, gate.packets, 1)
    assert read(media.api, "text", ref["doc_id"], token).status_code == 200


@pytest.mark.parametrize("mode", ["stable", "revoke"])
def test_stop_while_waiting_and_duplicate(media, monkeypatch, mode):
    ask, ref, rid, token = prepare_case(media, "ask")
    gate = Gate()
    gate.install(monkeypatch, "prepare")

    def interrupt():
        if mode == "revoke":
            change(media, ref, token, "revoke")
        reply = media.api.post("/stop", params={"session_id": ref["session_id"], "rid": rid})
        assert reply.json()["status"] == "stopped"

    response = gate.run(ask, interrupt)
    assert "data: stopped" in response.text
    assert "data: duplicate" in ask().text
    assert not gate.packets
    assert not metrics.snapshot()["llm"]["calls"]
    rows = history(media.api, ref)
    assert len(rows) == 2
    assert rows[-1]["meta"]["stopped"]
    assert bool(rows[-1]["hits"]) == (mode == "stable")


def test_same_book_two_requests_keep_independent_lifetimes(media, monkeypatch):
    ask, ref, _, token = prepare_case(media, "ask")
    gate = Gate()
    gate.install(monkeypatch, "prepare")

    def interrupt():
        change(media, ref, token, "update")
        other = session(media.api, ref["doc_id"])
        result = graph(media.api, other, question(media.api, other))
        assert result["publication_versions"][ref["doc_id"]] != token

    result = gate.run(ask, interrupt)
    assert "data: error" in result.text
    assert len(gate.packets) == 1
    assert len(media.outgoing) == 1
    assert sample(ref["doc_id"], 2)[1] in media.outgoing[0]
    assert sample(ref["doc_id"], 1)[1] not in media.outgoing[0]
    assert not history(media.api, ref)[-1]["hits"]


@pytest.mark.parametrize("mode", ["steady", "update"])
def test_followup_rewrite(media, monkeypatch, mode):
    ask, ref, _, token = prepare_case(media, "ask")
    graph(media.api, ref, ask())
    metrics.reset()
    monkeypatch.setenv("FINRAG_QUERY_REWRITE", "1")
    gate = Gate()
    gate.install(monkeypatch, "prepare")

    def interrupt():
        if mode == "update":
            change(media, ref, token, mode)

    result = gate.run(lambda: question(media.api, ref), interrupt)
    if mode == "steady":
        graph(media.api, ref, result)
        assert len(gate.packets) == 2
        assert metrics.snapshot()["llm"]["stages"] == {"rewrite": 1, "generation": 1}
    else:
        assert_rejected(media, ref, result, gate.packets, 0)
