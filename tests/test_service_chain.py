"""Synthetic publication to ordinary question, selected review and persisted messages."""

import hashlib
import json
import re
from concurrent.futures import ThreadPoolExecutor
from secrets import token_hex
from threading import Event
from uuid import uuid4

import catalog_memory
import httpx
import pytest
from catalog_memory import catalog as catalog
from openai import OpenAI
from publication_transport import desk as desk
from publication_transport import shared_thread as shared_thread
from test_document_version import VERSION
from test_publication_intent import counts, intent, lookup, prepare, remove
from test_published_decoder import edition
from test_published_pages import contents, directory, read, submit
from test_publisher_lifespan import authenticated as authenticated
from test_publisher_lifespan import channel, headers, status
from test_publisher_lifespan import offline as offline

import gateway
import metrics
import rate_limit


@pytest.fixture
def media(offline, monkeypatch):
    monkeypatch.setenv("FINRAG_RERANK", "0")
    from limits import storage, strategies

    monkeypatch.setattr(rate_limit, "_limiter", strategies.MovingWindowRateLimiter(storage.MemoryStorage()))
    dialect = catalog_memory.dialect

    def translate(sql):
        return dialect(sql.replace(" AS BINARY", " AS TEXT").replace("IF(", "iif("))

    monkeypatch.setattr(catalog_memory, "dialect", translate)
    offline.sql.executescript("""
        CREATE TABLE session_meta(session_id TEXT PRIMARY KEY, doc_id TEXT, title TEXT, updated_at TEXT);
        CREATE TABLE sessions(id INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT, role TEXT,
                              content TEXT, hits TEXT, meta TEXT);
    """)
    outgoing, wire = [], []
    metrics.reset()
    monkeypatch.setenv("FINRAG_MODEL", "synthetic")

    def model(req):
        assert req.url.host == "model.invalid"
        wire.append((len(req.content), hashlib.sha256(req.content).hexdigest()))
        body = json.loads(req.content)
        shared = dict(id="offline", model="synthetic", created=1)
        if not body["stream"]:
            answer = dict(role="assistant", content="晨间观察记载")
            return httpx.Response(200, json=dict(**shared, object="chat.completion",
                                                choices=[dict(index=0, finish_reason="stop", message=answer)]))
        data = body["messages"][1]["content"]
        outgoing.append(data)
        label = re.search(r"\[[^\]\n]+ p\.\d+\]", data)
        assert label
        delta = dict(content=f"这是观察记录 {label[0]}。")
        frame = dict(**shared, object="chat.completion.chunk",
                     choices=[dict(index=0, delta=delta, finish_reason="stop")])
        return httpx.Response(200, text=f"data: {json.dumps(frame)}\n\ndata: [DONE]\n\n",
                              headers={"Content-Type": "text/event-stream"})

    with httpx.Client(transport=httpx.MockTransport(model), trust_env=False) as transport:
        client = OpenAI(api_key=token_hex(), base_url="https://model.invalid/v1", max_retries=0, http_client=transport)
        monkeypatch.setattr(gateway, "_get_client", lambda: client)
        with channel(offline, monkeypatch) as c:
            c.outgoing, c.wire, c.store = outgoing, wire, offline
            yield c


def sample(name, n):
    if name.endswith(".pdf"):
        return edition(n)[0], f"Edition {n} page 1"
    key = f"晨间观察第{n}版"
    return ("南岸芦苇。"+key+"，蓝鸟在日出后落在灯塔。记录于清晨。").encode(), key


def session(api, name):
    row = api.post("/sessions/new", params={"doc_id": name})
    assert row.status_code == 200
    return dict(doc_id=name, session_id=row.json()["session_id"])


def history(api, ref):
    response = api.get("/sessions/messages", params=ref)
    assert response.status_code == 200
    return response.json()["messages"]


def question(api, ref):
    return api.get("/ask", params=dict(**ref, rid=uuid4().hex, problem="晨间观察 Edition page 1 记载了什么？"))


def graph(api, ref, response):
    assert response.status_code == 200
    events = [(part.splitlines()[0][7:], part.split("data: ", 1)[1])
              for part in response.text.strip().replace("\r\n", "\n").split("\n\n") if part.startswith("event: ")]
    assert events[-1] == ("done", "ok")
    result, = [json.loads(v) for k, v in events if k == "evidence"]
    assert result == history(api, ref)[-1]["meta"]["evidence_v1"]
    return result


def review(api, ref, evidence, quote, **options):
    hit = next(s for s in evidence["sources"] if quote in s["text"])
    body = dict(sid=ref["session_id"], rid=uuid4().hex, turn_id=evidence["turn_id"], question="核实这句",
                selections=[dict(source_id=hit["id"], quote=quote)])
    return api.post("/ask/evidence", json=body, **options)


@pytest.mark.parametrize("name", ["wave.txt", "wave.pdf"])
def test_from_publication_to_review(media, name):
    c, api = media, media.api
    data, marker = sample(name, 1)
    key = intent()
    assert api.post("/upload", **prepare({}, name, data)).status_code >= 400
    replies = [api.post("/upload", **prepare(key, name, data)) for _ in range(7)]
    assert all(r.status_code == 200 for r in replies)
    job, = {r.json()["job_id"] for r in replies}
    assert counts(c.store, c) == (7, 1, 1, 1, 1, 0)
    for response in (lookup(api, key), status(api, job)):
        assert response.status_code == 200
        assert response.json()['job']['job_id'] == job
    print('DELIVERY', name, counts(c.store, c))
    token = directory(api)[name]
    text = contents(read(api, "text", name, token)).decode()
    assert marker in text
    ref = session(api, name)
    result = question(api, ref)
    print("PUBLIC", name, "published", len(text), "answer", result.status_code, "calls", len(c.outgoing))
    assert len(c.outgoing) == 1
    assert marker in c.outgoing[0]
    evidence = graph(api, ref, result)
    hit = next(s for s in evidence["sources"] if marker in s["text"])
    assert any(row[0] == "query" for row in c.store.index.calls)
    location = read(api, "locate", name, token, chunk_id=hit["id"])
    assert location.status_code == 200
    pos = location.json()
    segment = text[pos["start"]:pos["end"]]
    assert marker in segment
    print('POSITION', name, pos['start'], pos['end'], hashlib.sha256(segment.encode()).hexdigest())
    if name.endswith(".pdf"):
        assert pos["span_sha256"] == hashlib.sha256(segment.encode()).hexdigest()
    graph(api, ref, review(api, ref, evidence, marker))
    assert len(history(api, ref)) == 4
    assert len(c.outgoing) == 2
    assert marker in c.outgoing[-1]
    changed, new = sample(name, 2)
    assert len(data) == len(changed)
    submit(api, changed, name, token)
    assert status(api, job).status_code == 200
    assert read(api, "locate", name, token, chunk_id=hit["id"]).status_code == 409
    assert review(api, ref, evidence, marker).status_code == 409
    assert len(history(api, ref)) == 4
    assert len(c.outgoing) == 2
    newer = session(api, name)
    graph(api, newer, question(api, newer))
    assert new in c.outgoing[-1]
    assert marker not in c.outgoing[-1]
    c.deny.add((7, "books"))
    assert review(api, ref, evidence, marker).status_code != 200
    assert len(c.outgoing) == 3
    assert len(c.wire) == 3

def test_recreated_text_cannot_authorize_original(media):
    c, name = media, "reef.txt"
    api = c.api
    data, marker = sample(name, 1)
    submit(api, data, name)
    token = directory(api)[name]
    ref = session(api, name)
    evidence = graph(api, ref, question(api, ref))
    assert evidence["publication_versions"] == {name: token}
    assert remove(api, {**intent(), VERSION: token}, name).status_code == 200
    assert read(api, "text", name).status_code == 404
    assert review(api, ref, evidence, marker).status_code == 409
    submit(api, data, name)
    current = directory(api)[name]
    assert token != current
    assert read(api, "text", name, current).status_code == 200
    assert review(api, ref, evidence, marker).status_code == 409
    assert remove(api, {**intent(), VERSION: token}, name).status_code == 409
    assert directory(api)[name] == current
    assert len(c.outgoing) == 1
    assert len(history(api, ref)) == 2


def test_lost_object_and_changed_membership(media):
    c, name = media, "ice.txt"
    api = c.api
    data, marker = sample(name, 1)
    submit(api, data, name)
    ref = session(api, name)
    evidence = graph(api, ref, question(api, ref))
    c.deny.add((8, "books"))
    assert review(api, ref, evidence, marker, headers=headers(8)).status_code == 404
    other = api.get("/ask", params={"problem": "记录", "doc_id": name}, headers=headers(8))
    assert "event: evidence" not in other.text
    assert "data: error" in other.text
    assert api.get("/book/text", params={"doc_id": name}, headers=headers(8)).status_code == 403
    assert contents(read(api, name=name)) == data
    head, = c.store.db.snapshot().live
    path = c.store.files.root / "final" / head.generation / name
    c.store.files.files[path] = b"x" * len(data)
    assert read(api, name=name).status_code == 503
    assert review(api, ref, evidence, marker).status_code == 409
    assert "data: error" in question(api, session(api, name)).text
    assert len(c.outgoing) == 1
    assert len(history(api, ref)) == 2


@pytest.mark.parametrize("race", ["revoke", "update"])
def test_switch_after_search(media, monkeypatch, race):
    c, name = media, "bar.txt"
    api = c.api
    submit(api, sample(name, 1)[0], name)
    old = directory(api)[name]
    ref = session(api, name)
    arrived, release = Event(), Event()
    send = httpx.MockTransport.handle_request

    def delay(client, req):
        result = send(client, req)
        command = json.loads(req.headers["X-Publication"])
        if command.get("reading", {}).get("part") == "matches":
            assert "question" not in command["reading"]
            arrived.set()
            assert release.wait(10)
        return result

    monkeypatch.setattr(httpx.MockTransport, "handle_request", delay)
    with ThreadPoolExecutor(1) as pool:
        task = pool.submit(question, api, ref)
        try:
            assert arrived.wait(6)
            if race == "update":
                submit(api, sample(name, 2)[0], name, old)
            else:
                c.deny.add((7, "books"))
        finally:
            release.set()
    result = task.result()
    assert "data: error" in result.text
    assert "event: evidence" not in result.text
    assert "event: sources" not in result.text
    assert not c.outgoing
    assert all("evidence_v1" not in (m.get("meta") or {}) for m in history(api, ref))


def test_four_turns_five_calls(media, monkeypatch):
    api, name = media.api, "port.txt"
    data, marker = sample(name, 1)
    submit(api, data, name)
    ref = session(api, name)
    before = sum(action == "query" for action, _ in media.store.index.calls)
    assert before == 2
    monkeypatch.setenv("FINRAG_QUERY_REWRITE", "1")

    first = graph(api, ref, question(api, ref))
    second = graph(api, ref, question(api, ref))
    assert first["turn_id"] != second["turn_id"]
    for old in (second, first):
        answer = graph(api, ref, review(api, ref, old, marker))
        assert answer["parent_turn_id"] == old["turn_id"]
    rows = history(api, ref)
    assert len(rows) == 8
    assert len(media.outgoing) == 4
    assert all(marker in prompt for prompt in media.outgoing)
    after = sum(action == "query" for action, _ in media.store.index.calls)
    assert after == before + 2
    assert media.store.index.embed.embed_query.call_count == 2
    print("CHAIN questions=4 history=8 index.publish=2 index.search=2 rewrite=1 generation=4")
    assert len({m["meta"]["question_id"] for m in rows}) == 4
    assert all(m["meta"]["question_id"] == r["meta"]["question_id"]
               for m, r in zip(rows[::2], rows[1::2], strict=True))
    assert len(media.wire) == 5
    stats = api.get("/stats").json()["llm"]
    assert stats["calls"] == stats["usage_missing"] == 5
    assert stats["stages"] == {"rewrite": 1, "generation": 4}
    for size, fingerprint in media.wire:
        print("TERMINAL", size, fingerprint)
    media.deny.add((7, "books"))
    assert "data: error" in question(api, ref).text
    assert len(media.wire) == 5
    assert len(media.outgoing) == 4


def test_explicit_versions_and_missing_proof(media):
    c, name = media, "dawn.txt"
    api = c.api
    data, marker = sample(name, 1)
    submit(api, data, name)
    ref = session(api, name)
    old = directory(api)[name]
    evidence = graph(api, ref, question(api, ref))
    db = c.store.sql
    record, = db.execute("SELECT meta FROM sessions WHERE role='assistant'").fetchone()
    saved = json.loads(record)
    del saved["evidence_v1"]["publication_versions"]
    db.execute("UPDATE sessions SET meta=? WHERE role='assistant'", (json.dumps(saved),))
    assert review(api, ref, evidence, marker).status_code == 409
    submit(api, data, name, old)
    denied = api.get("/ask", params=dict(problem="晨间", doc_id=name), headers={VERSION: old})
    assert "data: error" in denied.text
    assert len(history(api, ref)) == 2
    assert len(c.outgoing) == 1


def test_unprovisioned_never_uses_local_files(offline, monkeypatch):
    from fastapi.testclient import TestClient

    import main
    import store

    def forbidden(*args, **kwargs):
        pytest.fail("unexpected file access")

    monkeypatch.setattr(rate_limit, "_get_limiter", lambda: None)
    monkeypatch.setattr(store, "_signature", forbidden)
    monkeypatch.setattr(gateway, "chat", forbidden)
    with TestClient(main.app, headers=headers()) as api:
        failed = api.get("/ask", params=dict(problem="记录", doc_id="fall.txt"))
        assert "data: error" in failed.text
        assert "event: sources" not in failed.text

@pytest.mark.parametrize("twice", [False, True])
def test_published_overlap(media, monkeypatch, twice):
    from tests.test_page_continuity import BOTH, FALSE, SINGLE, Z

    for key, value in dict(CHUNK_MODE="fixed", CHUNK_SIZE="600", CHUNK_OVERLAP="80", PAGE_EXPAND="1",
                           PAGE_EXPAND_CHARS="1800", PAGE_EXPAND_NEIGHBORS="2").items():
        monkeypatch.setenv("FINRAG_" + key, value)
    api, name = media.api, "surface.txt"
    source = BOTH if twice else SINGLE
    submit(api, source.encode(), name)
    version = directory(api)[name]
    assert contents(read(api, name=name, token=version)).decode() == source
    ref = session(api, name)
    evidence = graph(api, ref, question(api, ref))
    assert media.outgoing[0].count(FALSE) == source.count(FALSE)
    rows = api.get("/book", params={"doc_id": name}, headers={VERSION: version}).json()["chunks"]
    assert len(rows) >= 2
    for row in evidence["sources"][:2]:
        point = read(api, "locate", name, version, chunk_id=row["chunk_id"]).json()
        original = next(r for r in rows if r["id"] == row["chunk_id"])
        assert source[point["start"]:point["end"]] == original["text"]
        body = dict(sid=ref["session_id"], turn_id=evidence["turn_id"], question="核对")
        for quote, ok in ((FALSE, twice), (Z, not twice)):
            selected = [dict(source_id=row["id"], quote=quote)]
            before = len(media.wire), len(history(api, ref))
            response = api.post("/ask/evidence", json=dict(**body, rid=uuid4().hex, selections=selected))
            assert response.status_code == (200 if ok else 409)
            if not ok:
                assert (len(media.wire), len(history(api, ref))) == before
    assert len(media.wire) == 3
    print("OVERLAP", len(source), media.outgoing[0].count(FALSE), len(media.wire), len(history(api, ref)))


def test_lost_generation_and_other_book(media):
    name, other = "reed.txt", "night.txt"
    api = media.api
    for n, doc in enumerate((name, other), 1):
        submit(api, sample(doc, n)[0], doc)
    tokens = directory(api)
    ref = session(api, name)
    evidence = graph(api, ref, question(api, ref))
    assert sample(other, 2)[1] not in media.outgoing[0]
    response = api.get("/ask", params={"problem": "晨间观察", "doc_id": name, "doc_ids": other})
    assert "data: ok" in response.text
    assert all(sample(doc, n)[1] in media.outgoing[1] for n, doc in enumerate((name, other), 1))
    generation = next(h.generation for h in media.store.db.snapshot().live if h.request.doc_id == name)
    medium = media.store.files
    medium.files = {p: v for p, v in medium.files.items() if generation not in p.parts}
    assert read(api, name=name, token=tokens[name]).status_code == 503
    assert read(api, "locate", name, tokens[name], chunk_id=name + "_001").status_code == 503
    assert review(api, ref, evidence, sample(name, 1)[1]).status_code == 409
    assert len(history(api, ref)) == 2
    assert len(media.wire) == 2
