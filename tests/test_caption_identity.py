"""PDF identity, cache provenance and the two read-only failure contracts."""

import json
from hashlib import sha256
from pathlib import Path

import pytest

from tests import test_pdf_read_cost as pages

vlm = pages.vlm


@pytest.fixture
def book(request, monkeypatch):
    monkeypatch.setattr(pages, "PDF", Path("synthetic") / getattr(request, "param", "reefs.pdf"))
    yield from pages.pdf.__wrapped__(monkeypatch)


def assert_isolated(book):
    pages.read_three(book)
    assert pages.store.load_chunks()[0]["text"] == pages.BODY
    assert pages.ingest_pdf.ingest_path(pages.PDF)[0]["text"] == pages.BODY


@pytest.mark.parametrize(("other", "book"), [
    ("co+a.pdf", "co_a.pdf"), ("co_a.pdf", "co+a.pdf"),
    ("湿地 甲.pdf", "湿地_甲.pdf"), ("a=b.pdf", "a+b.pdf"),
    ("co_a.pdf", "co_a.pdf"), ("river.pdf", "river.pdf"),
], indirect=["book"])
def test_no_unproven_legacy_reuse_or_rebill(book, other):
    key = vlm._legacy(other)
    assert key == vlm._legacy(pages.PDF.name)
    original = json.dumps(dict(sig=[111, 1], pages={"1": pages.CAP}))
    book.files[key] = original
    assert_isolated(book)
    assert book.files == {key: original}
    assert not book.calls


@pytest.mark.parametrize("mismatch", ["name", "digest", "absent"])
def test_v2_needs_both_source_and_contents(book, mismatch):
    data = dict(sig=[111, 1], pages={"1": pages.CAP}, policy=vlm._policy())
    if mismatch != "absent":
        name = "another.pdf" if mismatch == "name" else pages.PDF.name
        blob = book.blob if mismatch == "name" else b"Y" * 111
        data["source"] = dict(name_sha256=sha256(name.encode()).hexdigest(), sha256=sha256(blob).hexdigest())
    key = vlm._cache_file(pages.PDF.name)
    book.files[key] = original = json.dumps(data)
    assert_isolated(book)
    assert book.files == {key: original}
    assert not book.calls


def test_same_name_size_and_time_replacement_invalidates_warm_captions(book):
    pages.ingest_pdf.ingest_path(pages.PDF)
    pages.read_three(book, pages.CAP)
    assert pages.CAP in pages.store.load_chunks()[0]["text"]
    saved = dict(book.files)
    book.blob = b"Y" * 111
    assert_isolated(book)
    assert len(book.calls) == 1
    assert book.files == saved


def test_identical_stat_replacement_during_generation_cannot_publish(book):
    def swap():
        book.blob = b"Y" * 111
        return pages.CAP

    book.reply = swap
    assert pages.ingest_pdf.ingest_path(pages.PDF)[0]["text"] == pages.BODY
    assert_isolated(book)
    assert len(book.calls) == 1


@pytest.mark.parametrize("endpoint", ["text", "locate"])
def test_failed_reader_has_safe_traceable_500(book, monkeypatch, caplog, endpoint):
    sentinel = "private-volume/secret-document"

    def failure(*a, **kw):
        raise RuntimeError(sentinel)

    monkeypatch.setattr(vlm.pymupdf, "open", failure)
    params = dict(doc_id=pages.PDF.name, chunk_id=pages.PDF.name + "_001")
    caplog.set_level("INFO", logger="routers.reader")
    response = book.client.get("/book/" + endpoint, params=params)
    assert response.status_code == 500
    assert response.json() == {"ok": False, "error": "暂时无法读取这份资料，请稍后重试。"}
    assert sentinel not in caplog.text + response.text
    assert pages.PDF.name not in response.text
    errors = [rec for rec in caplog.records if rec.name == "routers.reader"]
    assert all(pages.PDF.name not in rec.message for rec in errors)
    assert any(endpoint in rec.message and not rec.exc_info for rec in errors)
    reference = response.headers["X-Error-Id"]
    assert len(reference) == 32
    assert any(reference in rec.message for rec in errors)
    assert not book.calls


@pytest.mark.parametrize("book", ["co+a.pdf", "co_a.pdf"], indirect=True)
@pytest.mark.parametrize("own", [False, True])
def test_proven_legacy_source_survives_only_for_its_owner(book, own):
    pair = {"co+a.pdf": "co_a.pdf", "co_a.pdf": "co+a.pdf"}
    name = pages.PDF.name if own else pair[pages.PDF.name]
    source = dict(name_sha256=sha256(name.encode()).hexdigest(), sha256=sha256(book.blob).hexdigest())
    cache = vlm._legacy(name)
    book.files[cache] = original = json.dumps(dict(sig=[111, 1], pages={"1": pages.CAP}, source=source))
    if own:
        pages.read_three(book, pages.CAP)
        assert pages.CAP in pages.store.load_chunks()[0]["text"]
        assert pages.CAP in pages.ingest_pdf.ingest_path(pages.PDF)[0]["text"]
    else:
        assert_isolated(book)
    assert not book.calls
    assert book.files == {cache: original}


@pytest.mark.parametrize("limit", [0, 1, 3])
@pytest.mark.parametrize("value", [pages.CAP, pages.EMPTY, "", None, TimeoutError()])
def test_reservation_is_still_per_version_across_reopens(book, monkeypatch, value, limit):
    now = 1000
    monkeypatch.setattr(vlm, "time", lambda: now)
    monkeypatch.setenv("FINRAG_VLM_MAX_PAGES", str(limit))
    book.reply = value
    book.page_count = 3
    for step in (0, 0, 61):
        now += step
        for index in range(1, 4):
            vlm.page_caption(pages.PDF, index, page_obj=book.page)
        assert len(book.calls) == limit
    book.page_count = 1
    pages.read_three(book, value if value == pages.CAP and limit else "")
    assert len(book.calls) == limit


def test_missing_signature_does_not_authorize_resubmission(book):
    source = dict(name_sha256=sha256(pages.PDF.name.encode()).hexdigest(), sha256=sha256(book.blob).hexdigest())
    key = vlm._legacy(pages.PDF.name)
    book.files[key] = original = json.dumps(dict(pages={"1": pages.CAP}, source=source))
    assert_isolated(book)
    assert book.files == {key: original}
    assert not book.calls
