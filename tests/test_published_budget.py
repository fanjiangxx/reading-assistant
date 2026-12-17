"""Meter publication separately from each cold request on the same sealed version."""

from collections import Counter
from hashlib import sha256
from unittest.mock import Mock

import pytest
from catalog_memory import catalog as catalog
from publication_transport import desk as desk
from publication_transport import shared_thread as shared_thread
from test_document_version import VERSION
from test_pdf_snapshot import case as case
from test_pdf_snapshot import images, produce
from test_pdf_snapshot import read as legacy_read
from test_published_pages import directory, read, submit
from test_publisher_lifespan import authenticated as authenticated
from test_publisher_lifespan import channel
from test_publisher_lifespan import offline as offline

import catalog_objects
import catalog_versions
import ocr
import pdf_input
import vlm_caption

NAME = "coast.pdf"


def transports(mp, scans, notes, labels):
    def recognize(image):
        scans.append(labels[sha256(image).digest()])
        return "SCAN_" + scans[-1]

    mp.setenv("FINRAG_CHUNK_SIZE", "600")
    mp.setenv("FINRAG_CHUNK_OVERLAP", "80")
    mp.setenv("FINRAG_OCR", "1")
    mp.setenv("FINRAG_VLM_CAPTION", "0")
    mp.setenv("FINRAG_PDF_TABLES", "0")
    mp.setattr(ocr, "ocr_available", lambda: True)
    mp.setattr(ocr, "_run_tesseract", recognize)
    mp.setattr(vlm_caption, "_ask_vlm", notes)


def observe(mp, body, *, name=NAME):
    counts = Counter()
    original = catalog_objects._read

    def load(path):
        data = original(path)
        if path.name == name:
            assert data == body
            counts["reads"] += 1
        return data

    def watched(module):
        digest = module.digest

        def measure(data):
            if data == body:
                counts["hashes"] += 1
            return digest(data)

        return measure

    mp.setattr(catalog_objects, "_read", load)
    for module in (catalog_objects, catalog_versions):
        mp.setattr(module, "digest", watched(module))
    for module in (pdf_input, vlm_caption):
        mp.setattr(module, "file_digest", Mock(side_effect=AssertionError("streamed source")))
        mp.setattr(module, "sha256", Mock(side_effect=AssertionError("legacy digest")))
    return counts


def exercise(api, action, token):
    url = "/book" if action == "chunks" else "/book/" + action
    r = api.get(url, params=dict(doc_id=NAME, chunk_id=NAME + "_001"), headers={VERSION: token})
    assert r.status_code == 200
    assert r.headers[VERSION] == token
    obj = r.json()
    if action == "chunks":
        return obj["chunks"][0]["text"]
    if action == "locate":
        assert obj["start"] == 0
        assert obj["end"] == len(obj["preview"])
        return obj["preview"]
    return obj["text"]


@pytest.mark.parametrize("count", [1, 4, 8])
def test_one_read_and_one_source_digest_per_get(offline, monkeypatch, count):
    body = produce("OLD", 18, count=count)
    scans, notes = [], Mock(return_value="MARK_OLD")
    transports(monkeypatch, scans, notes, {})
    monkeypatch.setenv("FINRAG_VLM_CAPTION", "1")
    monkeypatch.setenv("FINRAG_VLM_MAX_PAGES", "20")
    monkeypatch.setattr(vlm_caption, "looks_like_chart", lambda *a, **kw: True)
    with channel(offline, monkeypatch) as c:
        submit(c.api, body, NAME)
        version = directory(c.api)[NAME]
        assert notes.call_count == count
        meter = observe(monkeypatch, body)
        for action in ("text", "locate", "chunks") * 2:
            meter.clear()
            assert "MARK_OLD" in exercise(c.api, action, version)
            print("COST", count, action, dict(meter))
            assert meter == {"reads": 1, "hashes": 1}
        assert notes.call_count == count
        assert not scans


@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("action", ["text", "locate", "chunks", "ingest"])
def test_only_publish_once_per_scanned_page(offline, monkeypatch, action, reverse):
    blobs = dict(OLD=produce("OLD", 18, scanned=True), NEW=produce("NEW", 220, scanned=True))
    assert len(blobs["OLD"]) == len(blobs["NEW"])
    order = ["NEW", "OLD"] if reverse else ["OLD", "NEW"]
    scans, notes = [], Mock()
    transports(monkeypatch, scans, notes, images(blobs, scanned=True))
    with channel(offline, monkeypatch) as c:
        token = None
        for n, tag in enumerate(order, 1):
            submit(c.api, blobs[tag], NAME, token)
            current = directory(c.api)[NAME]
            if token:
                assert read(c.api, "text", NAME, token).status_code == 409
            token = current
            assert scans == order[:n]
            if action == "ingest":
                assert offline.db.snapshot().revision == n
                assert offline.db.publish.call_count == n
            else:
                assert exercise(c.api, action, token) == "SCAN_" + tag
            for part in ("text", "locate", "chunks"):
                assert exercise(c.api, part, token) == "SCAN_" + tag
            assert scans == order[:n]
            assert not notes.called
        assert offline.db.publish.call_count == 2


def test_already_published_pdf_above_new_limit(offline, monkeypatch):
    body = produce("OLD", 18)
    scans, notes = [], Mock(return_value="MARK_OLD")
    transports(monkeypatch, scans, notes, {})
    monkeypatch.setattr(pdf_input, "SNAPSHOT_LIMIT", len(body))
    with channel(offline, monkeypatch) as c:
        submit(c.api, body, NAME)
        version = directory(c.api)[NAME]
        before = offline.files.files.copy()
        monkeypatch.setattr(pdf_input, "SNAPSHOT_LIMIT", len(body) - 1)
        monkeypatch.setenv("FINRAG_VLM_CAPTION", "1")
        snapshot = Mock(side_effect=AssertionError("legacy read"))
        monkeypatch.setattr(pdf_input, "open_pdf", snapshot)
        for action in ("text", "locate", "chunks"):
            result = exercise(c.api, action, version)
            assert "OLD chart." in result
            assert "MARK_" not in result
        assert offline.files.files == before
        assert not scans
        notes.assert_not_called()
        snapshot.assert_not_called()


def test_equal_length_corruption_still_blocks_published_reads(offline, monkeypatch):
    old, other = produce("OLD", 18, scanned=True), produce("NEW", 220, scanned=True)
    assert len(old) == len(other)
    scans = []
    transports(monkeypatch, scans, Mock(), images({"OLD": old}, scanned=True))
    with channel(offline, monkeypatch) as c:
        submit(c.api, old, NAME)
        token = directory(c.api)[NAME]
        objects = offline.files.files
        path, = (p for p in objects if p.name == NAME and objects[p] == old and p.parent.parent == offline.files.root / "final")
        with monkeypatch.context() as mp:
            mp.setitem(objects, path, other)
            assert read(c.api, "text", NAME, token).status_code == 503
            assert read(c.api, "page", NAME, token, page=1).status_code == 503
            assert c.api.get("/library?versions=1").status_code == 503
        assert exercise(c.api, "text", token) == "SCAN_OLD"
        assert scans == ["OLD"]
        assert offline.db.snapshot().revision == 1


def test_original_legacy_oversize_boundary(case, monkeypatch):
    case.images = images({"OLD": case.blob})
    monkeypatch.setattr(pdf_input, "SNAPSHOT_LIMIT", len(case.blob))
    assert "MARK_OLD" in legacy_read(case, "ingest")
    case.reads = 0
    before = case.files.copy()
    monkeypatch.setattr(pdf_input, "SNAPSHOT_LIMIT", len(case.blob) - 1)
    result = legacy_read(case, "ingest")
    assert "OLD chart." in result
    assert "MARK_" not in result
    assert case.reads == 0
    assert case.sent == ["OLD"]
    assert case.files == before


@pytest.mark.parametrize("count", [1, 4, 8])
def test_original_ingest_budget_separate_from_cold_api(case, count, monkeypatch):
    hashes = []
    case.blob = produce("OLD", 18, count=count)
    case.images = images({"OLD": case.blob})
    for module in (vlm_caption, pdf_input):
        direct, streamed = module.sha256, module.file_digest

        def snapshot(payload, original=direct):
            if payload == case.blob:
                hashes.append("snapshot")
            return original(payload)

        def stream(source, algorithm, original=streamed):
            hashes.append("stream")
            return original(source, algorithm)

        monkeypatch.setattr(module, "sha256", snapshot)
        monkeypatch.setattr(module, "file_digest", stream)
    assert "MARK_OLD" in legacy_read(case, "ingest")
    assert hashes == ["snapshot", "stream"]
    assert case.reads == 2
    for action in ("chunks", "ingest") * 2:
        hashes.clear()
        case.reads = 0
        assert "MARK_OLD" in legacy_read(case, action)
        assert case.reads == len(hashes) == (2 if action == "chunks" else 1)
        assert hashes[-1] == "snapshot"
    assert len(case.sent) == count


@pytest.mark.parametrize("reverse", [False, True])
def test_original_ocr_change_during_open(case, reverse):
    blobs = dict(OLD=produce("OLD", 18, scanned=True), NEW=produce("NEW", 220, scanned=True))
    assert len(blobs["OLD"]) == len(blobs["NEW"])
    case.images = images(blobs, scanned=True)
    first, second = ("NEW", "OLD") if reverse else ("OLD", "NEW")
    case.blob, case.swap = blobs[first], blobs[second]
    assert legacy_read(case, "ingest") == "SCAN_" + first
    assert legacy_read(case, "chunks") == "SCAN_" + second
    assert case.ocr == [first, second]
    assert not case.sent
