"""The reader can check one located PDF interval against its cached text."""

from contextlib import closing, contextmanager
from hashlib import sha256

import pytest
from fastapi.testclient import TestClient

import book_view
import ingest_pdf
import main
import store
from tests import test_answer_evidence as evidence
from tests import test_legacy_page_replay as legacy
from tests.test_page_continuity import BOTH, FALSE, SINGLE

lab = evidence.lab
desk = evidence.desk
shelf = legacy.shelf
DOC, CID = legacy.DOC, legacy.CID


def fingerprint(text):
    return sha256(text.encode("utf-8")).hexdigest()


@pytest.fixture
def reader(desk, shelf):
    with closing(TestClient(main.app)) as client:
        evidence.login(client, 1)
        yield client
    assert not desk.bodies
    assert not desk.wires


def locate(client, doc=DOC, cid=CID):
    return client.get("/book/locate", params={
        "doc_id": doc, "chunk_id": cid, "span_sha256": "f" * 64,
    })


def current(text):
    packet = legacy.old_packet(text)
    packet["sig"][1] = [list(stamp) for stamp in store._code_signature()]
    packet["chunks"] = []
    ingest_pdf._append_page(packet["chunks"], DOC, 3, text, "text")
    return packet


@pytest.mark.parametrize("warm", [True, False])
@pytest.mark.parametrize("historical", [True, False])
def test_authorized_interval_matches_current_reader_codepoints(reader, shelf, warm, historical):
    prefix = " \r\n🐋e\u0301"
    shelf.text = BOTH[:520] + prefix + BOTH[520 + len(prefix):1118] + "\n " + BOTH[1120:]
    packet = legacy.old_packet(shelf.text) if historical else current(shelf.text)
    legacy.publish(shelf, packet, warm)
    text = reader.get("/book/text", params={"doc_id": DOC}).json()["text"]
    assert text == "\n\n\n\n" + shelf.text
    response = locate(reader)
    assert response.status_code == 200
    assert shelf.reads == 2
    assert shelf.disk.read_text.call_count == (0 if warm else 1)
    assert response.json() == {
        "ok": True, "doc_id": DOC, "chunk_id": CID, "page": 3, "start": 524, "end": 1124,
        "char_count": len(text), "preview": text[524:684] + "…",
        "span_sha256": fingerprint(text[524:1124]),
    }


@pytest.mark.parametrize("warm", [True, False])
def test_same_preview_same_offsets_replaced_body(reader, shelf, warm):
    old = BOTH[520:1120]
    legacy.publish(shelf, legacy.old_packet(BOTH), warm)
    prior = locate(reader).json()
    shelf.text = BOTH[:700] + "变" + BOTH[701:]
    legacy.publish(shelf, current(shelf.text), warm)
    after = locate(reader).json()
    assert shelf.reads == 2
    assert prior.pop("span_sha256") == fingerprint(old)
    assert after.pop("span_sha256") == fingerprint(shelf.text[520:1120]) != fingerprint(old)
    assert after == prior


def test_replacement_after_capture_does_not_reopen_pdf(reader, shelf, monkeypatch):
    shelf.disk.stat.side_effect = FileNotFoundError
    captured = []

    @contextmanager
    def pages(path, *, captions, enhance):
        assert path.name == DOC
        assert not enhance
        captured.append(shelf.text)
        yield [(None, (shelf.text, False))]
        shelf.text = BOTH[:700] + "换" + BOTH[701:]

    monkeypatch.setattr(book_view, "pdf_pages", pages)
    for count in (1, 2):
        before = shelf.text
        hit = locate(reader).json()
        assert len(captured) == count
        assert (hit["start"], hit["end"]) == (520, 1120)
        assert hit["span_sha256"] == fingerprint(before[520:1120])
    assert captured[0] != captured[1]


def test_repeated_content_at_explicit_native_coordinate(reader, shelf, monkeypatch):
    monkeypatch.setenv("FINRAG_CHUNK_OVERLAP", "0")
    piece = SINGLE[:600]
    shelf.text = piece * 2
    legacy.publish(shelf, current(shelf.text))
    hit = locate(reader).json()
    assert (hit["start"], hit["end"]) == (604, 1204)
    assert hit["span_sha256"] == fingerprint(piece)


@pytest.mark.parametrize("cause", ["gap", "table", "unreadable", "absent"])
def test_unprovable_location_has_no_digest(reader, shelf, monkeypatch, cause):
    packet = legacy.old_packet(SINGLE)
    shelf.text = SINGLE
    if cause == "gap":
        packet["chunks"][1]["text"] = FALSE
    elif cause == "table":
        packet["chunks"][1].update(kind="table", text="| a | b |")
    elif cause == "unreadable":
        def fail(*args, **kwargs):
            raise OSError("unreadable")

        monkeypatch.setattr(book_view, "pdf_pages", fail)
    else:
        monkeypatch.setattr(book_view, "resolve_book_path", lambda name: None)
    legacy.publish(shelf, packet)
    response = locate(reader)
    assert response.status_code == (500 if cause == "unreadable" else 404)
    assert "span_sha256" not in response.json()


def test_non_pdf_response_unchanged(reader, shelf, monkeypatch):
    shelf.disk.stat.side_effect = FileNotFoundError
    monkeypatch.setattr(book_view, "_text_unit_texts", lambda path: [(1, BOTH)])
    name = "notes.txt"
    response = locate(reader, name, name + "_002")
    assert response.status_code == 200
    assert response.json() == {
        "ok": True, "doc_id": name, "chunk_id": name + "_002", "page": 1,
        "start": 520, "end": 1120, "char_count": len(BOTH), "preview": BOTH[520:680] + "…",
    }
    assert not shelf.reads


def test_sign_in_before_pdf_read(reader, shelf):
    with closing(TestClient(main.app)) as anonymous:
        response = locate(anonymous)
    assert response.status_code == 401
    assert "span_sha256" not in response.json()
    assert not shelf.reads
    shelf.disk.read_text.assert_not_called()
