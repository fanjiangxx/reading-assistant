"""Synthetic checks for the offline desk. No report, network or model required."""

import json
import re
import subprocess
from pathlib import Path
from threading import Event, Thread
from types import SimpleNamespace
from urllib.parse import urlencode, urljoin

import pytest

from tests import replay_desk as desk


def recording():
    books = [
        {"doc_id": d, "name": d, "title": f"报告{d}", "source_page": 2,
         "page_url": f"https://example.invalid/{d}#page=2"} for d in "AB"
    ]
    turns = []
    for n, docs in enumerate((["A"], ["A", "B"], ["A"])):
        question = f"问题{n}"
        params = {"problem": question, "doc_id": "A", "session_id": "old", "rid": str(n)}
        if len(docs) > 1:
            params["doc_ids"] = ",".join(docs)
        hits = [{"id": d + "_01", "doc_id": d, "page": 2, "text": "节录" + d} for d in docs]
        cites = [
            {**h, "marker": f"[{h['id']} p.2]", "source_position": i + 1,
             "quote": h["text"], "page_url": books[i]["page_url"]}
            for i, h in enumerate(hits) if n < 2
        ]
        answer = f"回答{n}" + "".join(c["marker"] for c in cites)
        turns.append({
            "question": question, "assistant_text": answer, "scope_doc_ids": docs,
            "request": {"method": "GET", "path": "/ask", "params": params},
            "source_count": len(hits), "citations": cites,
            "response": {"status": 200, "done": "ok", "events": [
                {"event": "rewrite", "data": {"retrieve_query": question, "method": "plain"}},
                {"event": "sources", "data": hits},
                {"event": "phase", "data": {"phase": "thinking"}},
                {"event": "phase", "data": {"phase": "answering"}},
                {"event": "token", "data": answer}, {"event": "done", "data": "ok"},
            ]},
            "history": {"before_count": 2 * n, "appended": [
                {"role": "user", "content": question, "meta": {}, "source_ids": []},
                {"role": "assistant", "content": answer, "meta": {"cite_ok": True},
                 "source_ids": [h["id"] for h in hits]},
            ]},
        })
    return {"books": books, "variants": {"current": {"turns": turns, "session_id": "old"}}}


def request(app, url, method="GET"):
    status, mime, body = app.handle(method, url)
    assert status == 200
    return json.loads(body) if mime.startswith("application/json") else body.decode()


def test_order_scope_and_fresh_session():
    data = recording()
    app = desk.Replay(data)
    turns = data["variants"]["current"]["turns"]
    sid = request(app, "/sessions/new?doc_id=A", "POST")["session_id"]

    def ask(n, **overrides):
        query = dict(turns[n]["request"]["params"], session_id=sid, rid=f"new-{n}")
        query.update(overrides)
        return request(app, "/ask?" + urlencode(query))

    messages = f"/sessions/messages?session_id={sid}&doc_id=A"
    assert request(app, messages)["messages"] == []
    for rejected in (ask(1), ask(0, problem="不同问题"), ask(0, session_id="old"), ask(0, rid=""),
                     ask(0, doc_id="B"), ask(0, doc_ids="A,B"), ask(0, passage="x")):
        assert "回答0" not in rejected
        assert "event: sources" not in rejected
        assert "data: error" in rejected
    assert "回答0" in ask(0)
    for scope in ("A", "B,A", "", "A,B,B"):
        assert "回答1" not in ask(1, doc_ids=scope)
    for changes in ({"problem": "#《A》问题1"}, {"problem": "#《B》问题1", "doc_ids": "A"},
                    {"problem": "#《B》别的问题"}):
        assert "回答1" not in ask(1, **changes)
    assert "回答1" not in ask(1, rid="new-0")
    assert "回答1" in ask(1)
    assert "回答2" not in ask(2, doc_ids="A,B")
    assert "回答2" in ask(2)
    assert "回答2" not in ask(2, rid="extra")
    history = request(app, messages)["messages"]
    assert [m["content"] for m in history] == [m["content"] for t in turns for m in t["history"]["appended"]]
    assert history[3]["hits"] == turns[1]["response"]["events"][1]["data"]
    fresh = request(app, "/sessions/new?doc_id=A", "POST")["session_id"]
    assert fresh != sid
    assert "回答0" in ask(0, session_id=fresh, rid="restart")


@pytest.mark.parametrize("doc", ["A", "B"])
def test_page_binding(doc):
    app = desk.Replay(recording())
    text = request(app, f"/book/text?doc_id={doc}")["text"]
    pos = request(app, f"/book/locate?doc_id={doc}&chunk_id={doc}_01")
    assert "离线回放" in text
    assert "预设回答" in text
    assert "节选" in text
    assert pos["page"] == 2
    assert text[pos["start"]:pos["end"]] == "节录" + doc
    other = "B" if doc == "A" else "A"
    assert app.handle("GET", f"/book/locate?doc_id={doc}&chunk_id={other}_01")[0] == 404


@pytest.mark.parametrize("field", ["request", "response", "history", "citations", "scope_doc_ids"])
def test_incomplete_turn_fails_closed(field):
    data = recording()
    data["variants"]["current"]["turns"][1].pop(field)
    with pytest.raises(ValueError, match="缺少必要字段"):
        desk.Replay(data)


@pytest.mark.parametrize(("part", "field", "value"), [
    ("query", "session_id", "another"), ("query", "doc_ids", "B,A"),
    ("query", "rid", "0"), ("citation", "source_position", 1),
    ("citation", "doc_id", "A"), ("citation", "quote", "别的原文"),
    ("history", "before_count", 0), ("turn", "assistant_text", "别的回答"),
])
def test_mismatched_recording_is_rejected(part, field, value):
    data = recording()
    turn = data["variants"]["current"]["turns"][1]
    groups = {"query": turn["request"]["params"], "citation": turn["citations"][1],
              "history": turn["history"], "turn": turn}
    groups[part][field] = value
    with pytest.raises(ValueError, match="不匹配|不符"):
        desk.Replay(data)


def test_repeated_parameters_cannot_skip_scope():
    app = desk.Replay(recording())
    sid = request(app, "/sessions/new?doc_id=A", "POST")["session_id"]
    params = urlencode(dict(problem="问题0", doc_id="A", session_id=sid, rid="x"))
    rejected = request(app, "/ask?" + params + "&doc_id=B")
    assert "event: sources" not in rejected
    assert "重复" in rejected
    assert "回答0" in request(app, "/ask?" + params)
    assert app.handle("GET", f"/sessions/messages?doc_id=B&session_id={sid}")[0] == 404


def test_enter_stops_the_local_rehearsal(monkeypatch):
    started, stopped = Event(), Event()

    def listen():
        started.set()
        stopped.wait(2)

    def enter(prompt):
        assert "回车" in prompt
        assert started.wait(1)
        return ""

    monkeypatch.setattr("builtins.input", enter)
    desk.interactive(SimpleNamespace(serve_forever=listen, shutdown=stopped.set))
    assert stopped.is_set()


@pytest.mark.parametrize("path", [
    "/static/", "/static/js/package.json", "/static/../main.py", "/static/%2e%2e/main.py",
    "/static/js/other.js", "/tests/replay_desk.py", "/.env", "/auth/login", "/upload", "/unknown",
])
def test_only_explicit_resources(path):
    app = desk.Replay(recording())
    assert app.handle("GET", path)[0] == 404
    assert app.handle("POST", path)[0] == 404


def test_all_desk_dependencies_are_served():
    app = desk.Replay(recording())
    pending = ["/"]
    seen = set()
    patterns = {
        "text/html": r'<(?:script|link)\b[^>]*\b(?:src|href)=["\']([^"\']+)',
        "text/javascript": r'(?:\bfrom\s*|(?<![\w-])import\s*(?:\(\s*)?)["\']([^"\'\s;()]+)',
        "text/css": r'@import\s+(?:url\(\s*)?["\']?([^"\'\s)]+)',
    }
    while pending:
        path = pending.pop()
        if path in seen:
            continue
        seen.add(path)
        status, mime, body = app.handle("GET", path)
        assert status == 200, path
        for ref in re.findall(patterns[mime.partition(";")[0]], body.decode()):
            target = urljoin(path, ref)
            assert target.startswith("/static/")
            pending.append(target)
    assert any(path.startswith("/static/js/app.js") for path in seen)
    assert "/static/js/desk.js" in seen


@pytest.mark.parametrize("method", ["GET", "POST", "PUT", "DELETE"])
def test_model_settings_are_unavailable(method):
    app = desk.Replay(recording())
    for route in ("/settings/model", "/settings/model/test"):
        assert app.handle(method, route)[0] == 404


def browser_rehearsal():
    data = recording()
    replay = desk.Replay(data)
    with desk.DeskServer(replay) as server:
        worker = Thread(target=server.serve_forever)
        worker.start()
        try:
            payload = {"origin": "http://" + server.host, "primary": replay.primary,
                       "turns": data["variants"]["current"]["turns"]}
            result = subprocess.run(
                ["node", "tests/desk_browser.js", "--replay"], cwd=Path(__file__).resolve().parents[1],
                input=json.dumps(payload), encoding="utf-8", timeout=90, check=False,
            )
            assert result.returncode == 0
            session, = replay.sessions.values()
            assert len(session["rids"]) == len(set(session["rids"])) == 3
            assert len(session["messages"]) == 6
        finally:
            server.shutdown()
            worker.join()
