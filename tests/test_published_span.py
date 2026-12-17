"""Replay the legacy interval scenarios across both publication lifecycles."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from threading import Event
from unittest.mock import Mock

import httpx
import pymupdf
import pytest
from catalog_memory import catalog as catalog
from publication_transport import desk as desk
from publication_transport import shared_thread as shared_thread
from test_document_version import VERSION
from test_locate_span import BOTH, CID, DOC, FALSE, SINGLE, fingerprint
from test_publication_intent import counts
from test_published_pages import directory, read, submit
from test_publisher_lifespan import authenticated as authenticated
from test_publisher_lifespan import channel
from test_publisher_lifespan import offline as offline

import book_view
import catalog_reader
import gateway
import ingest_pdf
import ocr
import vlm_caption


@pytest.fixture
def library(offline, monkeypatch):
    for key, value in dict(CHUNK_MODE="fixed", CHUNK_SIZE="600", CHUNK_OVERLAP="80",
                           OCR="1", VLM_CAPTION="0", PDF_TABLES="0").items():
        monkeypatch.setenv("FINRAG_" + key, value)
    forbidden = Mock(side_effect=AssertionError("unexpected acquisition"))
    monkeypatch.setattr(gateway, "chat", forbidden)
    monkeypatch.setattr(gateway, "chat_once", forbidden)
    monkeypatch.setattr(gateway, "_get_client", forbidden)
    monkeypatch.setattr(ocr, "ocr_available", lambda: True)
    monkeypatch.setattr(ocr, "_run_tesseract", forbidden)
    monkeypatch.setattr(vlm_caption, "_ask_vlm", forbidden)
    monkeypatch.setattr(book_view, "resolve_book_path", forbidden)
    with channel(offline, monkeypatch) as active:
        active.store = offline
        yield active
    forbidden.assert_not_called()


def scan(c, mp, text, previous=None, *, historical=False):
    with pymupdf.open() as pdf:
        for i in range(3):
            page = pdf.new_page(width=80, height=80)
            page.draw_rect((5, 5, 15 + i, 20 if previous else 10))
        blob = pdf.tobytes(no_new_id=True)
    recognize = Mock(side_effect=["", "", text])
    append = ingest_pdf._append_page

    def legacy(chunks, *args):
        start = len(chunks)
        append(chunks, *args)
        for row in chunks[start:]:
            row.pop("page_span")

    with mp.context() as setup:
        setup.setattr(ocr, "_run_tesseract", recognize)
        if historical:
            setup.setattr(ingest_pdf, "_append_page", legacy)
        submit(c.api, blob, DOC, previous)
    assert recognize.call_count == 3
    return directory(c.api)[DOC]


def fetch(c, token, part="locate", *, name=DOC, cid=CID):
    before = counts(c.store, c)
    at = len(c.store.files.opens)
    charges = c.store.index.embed.embed_documents.call_count
    result = read(c.api, part, name, token, chunk_id=cid, span_sha256="f" * 64)
    opened = [(p.name, mode) for p, mode in c.store.files.opens[at:] if p.name == name]
    print("SPAN", part, result.status_code, result.headers.get(VERSION), len(opened), result.json().get("start"),
          result.json().get("end"), result.json().get("span_sha256"))
    assert opened == [(name, "rb")]
    assert result.status_code == 200
    assert result.headers[VERSION] == token
    assert "no-store" in result.headers["Cache-Control"]
    assert counts(c.store, c) == before
    assert c.store.index.embed.embed_documents.call_count == charges
    return result.json()


def rejected(reply, expected):
    print("DENIED", expected, reply.status_code, reply.json())
    assert reply.status_code == expected
    assert not {"text", "preview", "start", "end", "span_sha256"} & reply.json().keys()
    assert "internal-fault" not in reply.text


@pytest.mark.parametrize("warm", [True, False])
@pytest.mark.parametrize("historical", [True, False])
def test_authorized_interval_matches_current_reader_codepoints(library, monkeypatch, warm, historical):
    prefix = " \r\n🐋e\u0301"
    page = BOTH[:520] + prefix + BOTH[520 + len(prefix):1118] + "\n " + BOTH[1120:]
    token = scan(library, monkeypatch, page, historical=historical)
    if warm:
        assert fetch(library, token)["start"] == 524
    text = fetch(library, token, "text")["text"]
    assert text == "\n\n\n\n" + page
    probe = Mock(wraps=book_view.published_location)
    monkeypatch.setattr(book_view, "published_location", probe)
    hit = fetch(library, token)
    assert hit == {
        "ok": True, "doc_id": DOC, "chunk_id": CID, "page": 3, "start": 524, "end": 1124,
        "char_count": len(text), "preview": text[524:684] + "…",
        "span_sha256": fingerprint(text[524:1124]),
    }
    probe.assert_called_once()
    _, _, chunks, _ = probe.call_args.args
    assert chunks[1]["text"] == text[524:1124]
    assert ("page_span" in chunks[1]) is not historical


@pytest.mark.parametrize("warm", [True, False])
def test_same_preview_same_offsets_replaced_body(library, monkeypatch, warm):
    old = scan(library, monkeypatch, BOTH, historical=True)
    if warm:
        fetch(library, old, "text")
    prior = fetch(library, old)
    changed = BOTH[:700] + "变" + BOTH[701:]
    new = scan(library, monkeypatch, changed, old)
    assert new != old
    rejected(read(library.api, "locate", DOC, old, chunk_id=CID), 409)
    after = fetch(library, new)
    assert prior.pop("span_sha256") == fingerprint(BOTH[520:1120])
    assert after.pop("span_sha256") == fingerprint(changed[520:1120]) != fingerprint(BOTH[520:1120])
    assert after == prior


def test_replacement_after_capture_does_not_reopen_pdf(library, monkeypatch):
    old = scan(library, monkeypatch, BOTH)
    changed = BOTH[:700] + "换" + BOTH[701:]
    arrived, release = Event(), Event()
    send = httpx.MockTransport.handle_request
    start = len(library.store.files.opens)

    def delay(client, req):
        response = send(client, req)
        if not arrived.is_set():
            arrived.set()
            assert release.wait(10)
        return response

    with ThreadPoolExecutor(1) as pool, monkeypatch.context() as patch:
        patch.setattr(httpx.MockTransport, "handle_request", delay)
        future = pool.submit(read, library.api, "locate", DOC, old, chunk_id=CID)
        try:
            assert arrived.wait(5)
            opens = library.store.files.opens[start:]
            assert [mode for path, mode in opens if path.name == DOC] == ["rb"]
            new = scan(library, monkeypatch, changed, old)
            at = len(library.store.files.opens)
        finally:
            release.set()
        late = future.result()
    assert late.status_code == 200
    print("LATE", late.status_code, late.headers[VERSION], new, late.json()["start"], late.json()["end"])
    assert late.headers[VERSION] == old != new
    assert (late.json()["start"], late.json()["end"]) == (524, 1124)
    assert late.json()["span_sha256"] == fingerprint(BOTH[520:1120])
    assert not [p for p, _ in library.store.files.opens[at:] if p.name == DOC]
    assert fetch(library, new)["span_sha256"] == fingerprint(changed[520:1120])


def test_repeated_content_at_explicit_native_coordinate(library, monkeypatch):
    monkeypatch.setenv("FINRAG_CHUNK_OVERLAP", "0")
    piece = SINGLE[:600]
    token = scan(library, monkeypatch, piece * 2)
    hit = fetch(library, token)
    assert (hit["start"], hit["end"]) == (604, 1204)
    assert hit["span_sha256"] == fingerprint(piece)
    unsealed = scan(library, monkeypatch, piece * 2, token, historical=True)
    rejected(read(library.api, "locate", DOC, unsealed, chunk_id=CID), 503)


@pytest.mark.parametrize("cause", ["gap", "table", "unreadable", "absent"])
def test_unprovable_location_has_no_digest(library, monkeypatch, cause):
    if cause == "absent":
        rejected(read(library.api, "locate", DOC, chunk_id=CID), 404)
        assert not library.store.files.opens
        return
    token = scan(library, monkeypatch, SINGLE, historical=True)
    fetch(library, token)
    original = catalog_reader.Reader.read

    def damage(reader, name):
        doc = original(reader, name)
        rows = list(doc.chunks)
        rows[1] = dict(rows[1], text=FALSE) if cause == "gap" else dict(rows[1], kind="table", text="| a | b |")
        return replace(doc, chunks=tuple(rows))

    with monkeypatch.context() as patch:
        if cause == "unreadable":
            fault = Mock(side_effect=OSError("internal-fault"))
            patch.setattr(pymupdf, "open", fault)
        else:
            fault = Mock(wraps=damage)
            patch.setattr(catalog_reader.Reader, "read", lambda reader, name: fault(reader, name))
        rejected(read(library.api, "locate", DOC, token, chunk_id=CID), 503)
        fault.assert_called_once()
    assert fetch(library, token)["span_sha256"] == fingerprint(SINGLE[520:1120])


def test_non_pdf_response_unchanged(library):
    name = "notes.txt"
    submit(library.api, BOTH.encode(), name)
    token = directory(library.api)[name]
    cid = name + "_002"
    assert fetch(library, token, name=name, cid=cid) == {
        "ok": True, "doc_id": name, "chunk_id": cid, "page": 1,
        "start": 520, "end": 1120, "char_count": len(BOTH), "preview": BOTH[520:680] + "…",
    }


def test_missing_version_and_revocation_do_not_substitute_old_text(library, monkeypatch):
    token = scan(library, monkeypatch, BOTH)
    expected = fetch(library, token)
    at = len(library.store.files.opens)
    no_account = library.api.build_request("GET", "/book/locate", params={"doc_id": DOC, "chunk_id": CID})
    no_account.headers.pop("Authorization")
    rejected(library.api.send(no_account), 401)
    assert len(library.store.files.opens) == at
    rejected(read(library.api, "locate", DOC, token, chunk_id=DOC + "_099"), 404)
    library.deny.add((7, "books"))
    rejected(read(library.api, "locate", DOC, token, chunk_id=CID), 403)
    library.deny.clear()
    original = library.store.files.files

    class Missing(dict):
        def __contains__(self, path):
            return path.name != DOC and super().__contains__(path)

    with monkeypatch.context() as patch:
        patch.setattr(library.store.files, "files", Missing(original))
        rejected(read(library.api, "locate", DOC, token, chunk_id=CID), 503)
    assert fetch(library, token) == expected


def test_native_page_and_reader_codepoint(library, monkeypatch):
    monkeypatch.setenv("FINRAG_OCR", "0")
    lines = [f"{i:02d} " + "x" * 46 for i in range(25)]
    with pymupdf.open() as pdf:
        pdf.new_page()
        pdf.new_page()
        page = pdf.new_page()
        for i, line in enumerate(lines):
            page.insert_text((24, 30 + i * 16), line)
        blob = pdf.tobytes(no_new_id=True)
    submit(library.api, blob, DOC)
    token = directory(library.api)[DOC]
    text = fetch(library, token, "text")["text"]
    assert text == "\n" * 4 + "".join(line + "\n" for line in lines)
    hit = fetch(library, token)
    assert (hit["page"], hit["start"], hit["end"]) == (3, 524, 1124)
    assert hit["span_sha256"] == fingerprint(text[524:1124])
    assert hit["preview"] == text[524:684] + "…"
    assert counts(library.store, library) == (1, 1, 1, 1, 1, 0)
