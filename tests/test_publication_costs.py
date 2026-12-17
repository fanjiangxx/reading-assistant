"""Current two-application controls corresponding to the twelve legacy mixed-stage cases."""

import hashlib
from collections import Counter
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import Mock

import pymupdf
import pytest
from catalog_memory import catalog as catalog
from publication_transport import desk as desk
from publication_transport import shared_thread as shared_thread
from test_document_version import VERSION
from test_pdf_snapshot import images, produce
from test_publication_intent import intent, lookup, prepare
from test_published_budget import NAME, exercise, transports
from test_published_pages import directory, read
from test_publisher_lifespan import authenticated as authenticated
from test_publisher_lifespan import channel
from test_publisher_lifespan import offline as offline

import pdf_input
import vlm_caption

PARTS = ("text", "locate", "chunks")


@contextmanager
def meter(desk, mp, blob):
    start = len(desk.files.opens)
    direct, streamed = hashlib.sha256, hashlib.file_digest
    cost = Counter()

    def snapshot(data=b"", *args, **kwargs):
        if data == blob:
            cost["sha"] += 1
        return direct(data, *args, **kwargs)

    def stream(source, name, *args, **kwargs):
        result = streamed(source, name, *args, **kwargs)
        if result.digest() == direct(blob).digest():
            cost["stream"] += 1
        return result

    with mp.context() as patch:
        for module in (pdf_input, vlm_caption, hashlib):
            patch.setattr(module, "sha256", snapshot)
            patch.setattr(module, "file_digest", stream)
        yield cost
    for path, mode in desk.files.opens[start:]:
        if mode == "rb" and desk.files.files[path] == blob:
            area = "build" if "staging" in path.parts else "source" if path.name == NAME else "sealed"
            cost[area] += 1


def upload(api, blob, base=None):
    key = intent()
    command = {**key, VERSION: base} if base else key
    request = prepare(command, NAME, blob)
    reply = api.post("/upload", **request)
    assert reply.status_code == 200
    row = lookup(api, key).json()["job"]
    assert row["outcome"] == "ready"
    assert row["current"]
    assert row["job_id"] == reply.json()["job_id"]
    return request, row["job_id"]


def cold(desk, mp, case, blob, token, action):
    at = len(case.calls)
    with meter(desk, mp, blob) as cost:
        value = exercise(case.api, action, token)
    assert [row["action"] for row in case.calls[at:]] == ["books"]
    assert cost == {"source": 1, "sha": 1}
    return value


def notes_enabled(mp, limit):
    scans, notes = [], Mock(return_value="MARK_OLD")
    transports(mp, scans, notes, {})
    mp.setenv("FINRAG_VLM_CAPTION", "1")
    mp.setenv("FINRAG_VLM_MAX_PAGES", str(limit))
    mp.setattr(vlm_caption, "looks_like_chart", lambda *args, **kwargs: True)
    return scans, notes


@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("action", [*PARTS, "ingest"])
def test_scan_and_ocr_are_bound_to_open_content(offline, monkeypatch, action, reverse):
    blobs = dict(OLD=produce("OLD", 18, scanned=True), NEW=produce("NEW", 220, scanned=True))
    assert len(blobs["OLD"]) == len(blobs["NEW"])
    order = ["NEW", "OLD"] if reverse else ["OLD", "NEW"]
    scans, notes = [], Mock()
    transports(monkeypatch, scans, notes, images(blobs, scanned=True))
    with channel(offline, monkeypatch) as c:
        token = None
        gets = 0
        for ordinal, tag in enumerate(order, 1):
            payload = blobs[tag]
            request, job = upload(c.api, payload, token)
            if token:
                assert read(c.api, name=NAME, token=token).status_code == 409
            token = directory(c.api)[NAME]
            assert scans == order[:ordinal]
            assert c.api.post("/upload", **request).json()["job_id"] == job
            assert offline.db.publish.call_count == ordinal
            steps = PARTS * 2 if action == "ingest" else (action, *PARTS, *PARTS)
            for part in steps:
                assert cold(offline, monkeypatch, c, payload, token, part) == "SCAN_" + tag
                gets += 1
                assert scans == order[:ordinal]
                notes.assert_not_called()
        assert scans == order
        assert not notes.called
        print("OCR_REACHED", action, reverse, scans, gets, notes.call_count)


@pytest.mark.parametrize("count", [1, 4, 8])
def test_constant_pdf_passes_regardless_of_page_count(offline, monkeypatch, count):
    blob = produce("OLD", 18, count=count)
    scans, notes = notes_enabled(monkeypatch, count)
    with channel(offline, monkeypatch) as c:
        with meter(offline, monkeypatch, blob) as write:
            response = c.api.post("/upload", **prepare(intent(), NAME, blob))
        assert response.status_code == 200
        assert notes.call_count == count
        print("PUBLISH_COST", count, dict(write))
        assert write["stream"] == count + 5
        assert write["build"] == count + 8
        assert write["sha"] == 15
        assert write["source"] == 5
        assert write["sealed"] == 3
        version = directory(c.api)[NAME]
        for part in PARTS * 2:
            assert "MARK_OLD" in cold(offline, monkeypatch, c, blob, version, part)
        assert not scans
        assert notes.call_count == count
        c.deny.add((7, "books"))
        with meter(offline, monkeypatch, blob) as denied:
            assert read(c.api, name=NAME, token=version).status_code == 403
        assert not denied
        print("GET_REACHED", count, 6, notes.call_count)


def test_existing_caption_and_new_generation_limits(offline, monkeypatch):
    first, second = produce("OLD", 18), produce("NEW", 220)
    assert len(first) == len(second)
    scans, notes = notes_enabled(monkeypatch, 1)
    monkeypatch.setattr(pdf_input, "SNAPSHOT_LIMIT", len(first))
    with channel(offline, monkeypatch) as c:
        upload(c.api, first)
        version = directory(c.api)[NAME]
        assert notes.call_count == 1
        before = offline.files.files.copy()
        monkeypatch.setattr(pdf_input, "SNAPSHOT_LIMIT", len(first) - 1)
        monkeypatch.setenv("FINRAG_VLM_MAX_PAGES", "0")
        for enabled in ("1", "0"):
            monkeypatch.setenv("FINRAG_VLM_CAPTION", enabled)
            with monkeypatch.context() as mp:
                block = Mock(side_effect=AssertionError("legacy snapshot"))
                mp.setattr(pdf_input, "open_pdf", block)
                for part in PARTS:
                    value = cold(offline, mp, c, first, version, part)
                    assert "OLD chart." in value
                    assert "MARK_OLD" in value
                block.assert_not_called()
        assert offline.files.files == before
        assert notes.call_count == 1
        monkeypatch.setenv("FINRAG_VLM_CAPTION", "1")
        opener = pymupdf.open
        mapped = []

        def from_medium(*args, **kwargs):
            if args and isinstance(args[0], Path) and args[0].is_relative_to(offline.files.root):
                data = offline.files.files[args[0]]
                mapped.append(data)
                return opener("pdf", stream=data)
            return opener(*args, **kwargs)

        with monkeypatch.context() as mp:
            mp.setattr(pymupdf, "open", from_medium)
            key = intent()
            failed = c.api.post("/upload", **prepare({**key, VERSION: version}, NAME, second))
        assert failed.status_code == 409
        assert mapped == [second]
        assert lookup(c.api, key).json()["job"]["outcome"] == "failed"
        assert directory(c.api)[NAME] == version
        assert offline.db.publish.call_count == 1
        monkeypatch.setattr(pdf_input, "SNAPSHOT_LIMIT", len(second))
        upload(c.api, second, version)
        current = directory(c.api)[NAME]
        assert current != version
        assert read(c.api, name=NAME, token=version).status_code == 409
        for part in PARTS:
            value = cold(offline, monkeypatch, c, second, current, part)
            assert "NEW chart." in value
            assert "MARK_" not in value
        assert offline.db.publish.call_count == 2
        assert not scans
        assert notes.call_count == 1
        assert offline.sql.execute("SELECT SUM(used_slots) FROM catalog_caption_budget").fetchone() == (1,)
        print("LIMIT_REACHED", 6, failed.status_code, 3, notes.call_count)
