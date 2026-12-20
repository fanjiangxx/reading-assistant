"""Cold publication reads through the real ASGI applications, using a synthetic medium."""

import hashlib
import json
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from unittest.mock import Mock

import httpx
import pymupdf
import pytest
from catalog_memory import catalog as catalog
from fastapi.testclient import TestClient
from publication_transport import desk as desk
from publication_transport import shared_thread as shared_thread
from test_document_version import VERSION
from test_publication_intent import counts, intent, prepare, remove
from test_publisher_lifespan import authenticated as authenticated
from test_publisher_lifespan import channel, headers, status
from test_publisher_lifespan import offline as offline

import book_view
import catalog_reader
import ingest_pdf
import main

NAME, SIDE = "shell.txt", "coast.txt"


def body(name=NAME, number=1):
    return (f"{name} 样本第{number}版\n" + "海鸟观察记录逐字核对。早晨和傍晚分别测量两次潮位。\n" * 72).encode()


def directory(api):
    listing = api.get("/library?versions=1").json()
    assert listing["publication_protocol"] == 1
    return {row["name"]: row["version"] for row in listing["books"]}


def submit(api, data, name=NAME, token=None):
    fields = intent()
    if token:
        fields[VERSION] = token
    reply = api.post("/upload", **prepare(fields, name, data))
    assert reply.status_code == 200
    return reply.json()


def read(api, part="text", name=NAME, token=None, **params):
    return api.get("/book/" + part, params={"doc_id": name, **params}, headers={VERSION: token} if token else {})


def contents(reply):
    assert reply.status_code == 200
    assert "no-store" in reply.headers["Cache-Control"]
    payload = reply.json()
    assert payload["char_count"] == len(payload["text"])
    return payload["text"].encode()


def test_native_text_three_reads(offline, monkeypatch):
    d = offline
    with channel(d, monkeypatch) as c:
        api = c.api
        submit(api, body(SIDE), SIDE)
        submit(api, body())
        old = directory(api)
        first = read(api)
        updated = submit(api, body(number=2), token=old[NAME])
        new = directory(api)
        replies = [first, read(api), read(api)]
        print("NATIVE", updated["chunks"], [r.status_code for r in replies], counts(d, c))
        assert updated["chunks"] == 32
        assert counts(d, c) == (3, 3, 3, 3, 3, 0)
        assert old[SIDE] == new[SIDE]
        assert old[NAME] != new[NAME]
        for reply, version, data in zip(replies, [old, new, new], [body(), body(number=2), body(number=2)], strict=True):
            assert contents(reply) == data
            assert reply.headers[VERSION] == version[NAME]
            print("BYTES", len(data), hashlib.sha256(data).hexdigest(), reply.headers[VERSION])
        assert contents(read(api, name=SIDE)) == body(SIDE)
        stale = read(api, token=old[NAME])
        assert stale.status_code == 409
        for reply in (*replies, stale):
            print("REPLY", json.dumps(dict(status=reply.status_code, version=reply.headers.get(VERSION),
                                           cache=reply.headers.get("Cache-Control"), content=reply.json()),
                                      ensure_ascii=False))
        assert read(api, version=old[NAME]).status_code == 409
        assert read(api, version=old[NAME], token=new[NAME]).status_code == 400
        assert contents(read(api, token=new[NAME])) == body(number=2)


def test_deleted_recreated_and_missing(offline, monkeypatch):
    with channel(offline, monkeypatch) as c:
        api = c.api
        assert read(api).status_code == 404
        submit(api, body())
        old = directory(api)[NAME]
        assert remove(api, {**intent(), VERSION: old}, NAME).status_code == 200
        assert read(api).status_code == 404
        assert not directory(api)
        submit(api, body())
        assert read(api, token=old).status_code == 409
        assert contents(read(api)) == body()
        assert directory(api)[NAME] != old


@pytest.mark.parametrize("part", ["text", "pages", "structure", "page", "locate", "toc", "section", "context"])
def test_reader_never_falls_back(offline, monkeypatch, part):
    legacy = Mock(side_effect=AssertionError("legacy read"))
    monkeypatch.setattr(book_view, "list_data_files", legacy)
    with TestClient(main.app, headers=headers()) as api:
        assert read(api, part, chunk_id="one", section_id="1").status_code == 503
    with channel(offline, monkeypatch) as c:
        submit(c.api, body())
        c.deny.add((7, "books"))
        assert read(c.api, part, chunk_id="one", section_id="1").status_code == 403
        c.deny.clear()
        assert c.api.get("/book/text", params={"doc_id": NAME}, headers=headers(exp=1)).status_code == 401
    legacy.assert_not_called()


def test_authorized_projection_and_failed_cold_read(offline, monkeypatch):
    d = offline
    with channel(d, monkeypatch) as c:
        api = c.api
        job = submit(api, body())["job_id"]
        token = directory(api)[NAME]
        before = d.files.files.copy()
        billed = d.index.embed.embed_documents.call_count
        assert api.get("/book/text", params={"doc_id": NAME}, headers=headers(8)).status_code == 404
        assert contents(api.get("/book/text", params={"doc_id": NAME})) == body()
        assert status(api, job, 8).status_code == 403
        assert read(api, "pages").json() == {"ok": True, "kind": "none", "pages": 0}
        assert read(api, "structure").json() == {"ok": True, "page": 1, "blocks": []}
        assert read(api, "page").status_code == 404
        assert read(api, "toc").json()["sections"][0]["page"] == 1
        assert read(api, "section", section_id="1").json()["text"].encode() == body()
        chunks = api.get("/book", params={"doc_id": NAME}).json()["chunks"]
        assert len(chunks) == 32
        focus = chunks[1]
        loc = read(api, "locate", chunk_id=focus["id"]).json()
        assert body().decode()[loc["start"]:loc["end"]] == focus["text"]
        assert read(api, "context", chunk_id=focus["id"]).json()["focus_text"] == focus["text"]
        assert before == d.files.files
        assert billed == d.index.embed.embed_documents.call_count
        path, = [p for p in before if p.name == NAME and p.parent.parent == d.files.root / "final"]
        d.files.files[path] = body(number=2)
        for url in ("/book/text", "/book/pages", "/book/structure", "/library?versions=1"):
            assert api.get(url, params={"doc_id": NAME}).status_code == 503
        d.files.files[path] = before[path]
        assert contents(read(api, token=token)) == body()
        assert counts(d, c)[1:] == (1, 1, 1, 1, 0)


def test_change_during_read_and_old_response(offline, monkeypatch):
    with channel(offline, monkeypatch) as c, ThreadPoolExecutor(1) as pool:
        api = c.api
        submit(api, body())
        old = directory(api)[NAME]
        arrived, release = Event(), Event()
        send = httpx.MockTransport.handle_request

        def delay(client, req):
            response = send(client, req)
            if not arrived.is_set():
                arrived.set()
                assert release.wait(8)
            return response

        with monkeypatch.context() as patch:
            patch.setattr(httpx.MockTransport, "handle_request", delay)
            late = pool.submit(read, api, token=old)
            try:
                assert arrived.wait(4)
                submit(api, body(number=2), token=old)
                new = directory(api)[NAME]
                assert contents(read(api, token=new)) == body(number=2)
            finally:
                release.set()
        reply = late.result()
        assert contents(reply) == body()
        assert reply.headers[VERSION] == old
        assert reply.headers[VERSION] != new
        assert read(api, token=old).status_code == 409


def test_legacy_root_prevents_false_empty_and_writes(offline, monkeypatch):
    with channel(offline, monkeypatch) as c:
        legacy = Mock(return_value=[offline.files.root / NAME])
        monkeypatch.setattr(ingest_pdf, "list_data_files", legacy)
        assert c.api.get("/library?versions=1").status_code == 503
        assert read(c.api).status_code == 503
        reply = c.api.post("/upload", **prepare(intent(), NAME, body()))
        assert reply.status_code == 503
        assert reply.json()["ok"] is False
        assert "迁移" in reply.json()["error"]
        assert not {"sent", "job_id", "retryable"} & reply.json().keys()
        assert remove(c.api, {**intent(), VERSION: "0" * 64}, NAME).status_code == 503
        assert counts(offline, c)[1:] == (0, 0, 0, 0, 0)
        assert not offline.files.files


def test_pdf_snapshot_is_read_without_model_or_shared_media(offline, monkeypatch):
    name = "lake.pdf"
    with pymupdf.open() as doc:
        for i in (1, 2):
            page = doc.new_page()
            page.insert_text((50, 80), f"Observation number {i}. " * 4)
        data = doc.tobytes()
    with channel(offline, monkeypatch) as c:
        api = c.api
        submit(api, data, name)
        token = directory(api)[name]
        before = offline.files.files.copy()
        billed = offline.index.embed.embed_documents.call_count
        reply = read(api, name=name, token=token)
        assert b"Observation number 2." in contents(reply)
        meta = read(api, "pages", name, token)
        assert meta.json() == {"ok": True, "pages": 2, "kind": "pdf"}
        assert meta.headers[VERSION] == token
        image = read(api, "page", name, token, page=2)
        assert image.headers[VERSION] == token
        assert image.content.startswith(b"\x89PNG")
        assert "no-store" in image.headers["Cache-Control"]
        assert read(api, "page", name, token, page=3).status_code == 404
        assert offline.files.files == before
        assert offline.index.embed.embed_documents.call_count == billed


@pytest.mark.parametrize("race", ["revoke", "update"])
def test_recheck_after_snapshot(offline, monkeypatch, race):
    with channel(offline, monkeypatch) as c, ThreadPoolExecutor(1) as pool:
        submit(c.api, body())
        old = directory(c.api)[NAME]
        projecting, release = Event(), Event()
        render = catalog_reader.Reader.read

        def delay(*args):
            result = render(*args)
            if not projecting.is_set():
                projecting.set()
                assert release.wait(8)
            return result

        with monkeypatch.context() as patch:
            patch.setattr(catalog_reader.Reader, "read", delay)
            late = pool.submit(read, c.api)
            try:
                assert projecting.wait(4)
                if race == "revoke":
                    c.deny.add((7, "books"))
                else:
                    submit(c.api, body(number=2), token=old)
            finally:
                release.set()
        response = late.result()
        assert response.status_code == (403 if race == "revoke" else 503)
        assert "text" not in response.json()
        c.deny.clear()
        assert contents(read(c.api)) == body(number=1 if race == "revoke" else 2)


def test_mixed_receipt_and_unverified_absence(offline, monkeypatch):
    with channel(offline, monkeypatch) as c:
        submit(c.api, body())
        version = directory(c.api)[NAME]
        wire = dict(part="text", doc_id=NAME, version=version, data=dict(text="book", char_count=4))
        for other in ({"doc_id": SIDE}, {"version": "0" * 64}, {"part": "chunks"}, {"data": None},
                      {"path": "private"}):
            c.fail = {**wire, **other}
            assert read(c.api, token=version).status_code == 503
        c.fail = {"absent": SIDE}
        assert read(c.api).status_code == 503
        c.fail = "before"
        assert read(c.api).status_code == 503
        c.fail = ""
        assert contents(read(c.api)) == body()
        assert counts(offline, c)[1:] == (1, 1, 1, 1, 0)


@pytest.mark.parametrize("failure", ["absent", "unavailable"])
@pytest.mark.parametrize("part", ["text", "locate"])
def test_read_failure_reference_without_private_details(offline, monkeypatch, caplog, failure, part):
    with channel(offline, monkeypatch) as c:
        if failure == "unavailable":
            c.fail = "before"
        reply = read(c.api, part, chunk_id="one")
        assert reply.status_code == (404 if failure == "absent" else 503)
        ref = reply.headers["X-Error-Id"]
        assert len(ref) == 32
        assert any(ref in rec.message and part in rec.message and not rec.exc_info for rec in caplog.records)
        assert NAME not in reply.text + caplog.text
        assert "private address" not in reply.text + caplog.text
