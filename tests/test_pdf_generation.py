"""Synthetic pages. Any accidental shared cache access must be observable."""

import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from catalog_memory import catalog as catalog
from catalog_memory import request

import ocr
import pdf_input
import vlm_caption as vlm
from job_state import LEASE_SECONDS, digest


@pytest.fixture
def pages(monkeypatch):
    saved = []
    page = SimpleNamespace(get_pixmap=lambda **_: SimpleNamespace(tobytes=lambda *_: b"synthetic"))
    ask = Mock(return_value="figure")
    monkeypatch.setattr(ocr, "ocr_enabled", lambda: True)
    monkeypatch.setattr(ocr, "ocr_available", lambda: True)
    monkeypatch.setattr(ocr, "_run_tesseract", lambda *_: "print")
    monkeypatch.setattr(vlm, "caption_enabled", lambda: True)
    monkeypatch.setattr(vlm, "looks_like_chart", lambda *a, **k: True)
    monkeypatch.setattr(vlm, "_max_pages", lambda: 1)
    monkeypatch.setattr(vlm, "_ask_vlm", ask)
    monkeypatch.setattr(vlm, "_MODEL", lambda: "synthetic")
    monkeypatch.setattr(pdf_input.PdfVersion, "current", lambda self: True)
    monkeypatch.setattr(ocr, "snapshot_cache_file", lambda p: saved.append(p) or pytest.fail("shared OCR"))
    monkeypatch.setattr(vlm, "_writer_lock", lambda p: saved.append(p) or pytest.fail("shared caption"))
    return SimpleNamespace(page=page, ask=ask, saved=saved)


def scope(api, key, body=b"O"):
    req = request(api, key, body, name="sample.pdf")
    api.register(req)
    candidate = api.claim(req)
    path = Path(candidate.generation) / req.doc_id
    version = pdf_input.PdfVersion(path, (len(body), 1), digest(body))
    return candidate, version


def test_capture_shared_cache_leak(catalog, pages):
    api, _ = catalog
    candidate, version = scope(api, "item")
    with pdf_input.private_parse(candidate, version.path) as output:
        assert ocr.snapshot_text(version, pages.page, 1) == "print"
        assert vlm.document_captions(version, [pages.page], None, enhance=True) == {1: "figure"}
    assert json.loads(output["ocr"])["source"]["sha256"] == version.digest
    assert json.loads(output["captions"])["pages"] == {"1": "figure"}
    assert not pages.saved


def test_independent_generation_caches_and_same_version_budget(catalog, pages):
    api, memory = catalog
    a, first = scope(api, "first")
    b, second = scope(api, "second", b"B")
    with pdf_input.private_parse(a, first.path) as outer:
        with pdf_input.private_parse(b, second.path) as inner:
            assert vlm.document_captions(second, [pages.page], None, enhance=True)
        assert vlm.document_captions(first, [pages.page], None, enhance=True)
    assert json.loads(inner["captions"])["source"] != json.loads(outer["captions"])["source"]
    memory.now += LEASE_SECONDS
    retry = api.claim(a.request)
    late = pdf_input.PdfVersion(Path(retry.generation) / a.request.doc_id, (1, 9), first.digest)
    with pdf_input.private_parse(retry, late.path):
        assert vlm.document_captions(late, [pages.page], None, enhance=True) == {}
    assert pages.ask.call_count == 2
    assert not pages.saved


def test_private_cache_never_accepts_a_replacement(catalog, pages, monkeypatch):
    api, _ = catalog
    a, first = scope(api, "a")
    b, other = scope(api, "b", b"B")
    with pytest.raises(ValueError, match="版本"), pdf_input.private_parse(a, first.path):
        ocr.snapshot_text(other, pages.page, 1)
    with pytest.raises(ValueError, match="版本"), pdf_input.private_parse(b, other.path):
        vlm.document_captions(first, [pages.page], None, enhance=True)
    monkeypatch.setattr(pdf_input.PdfVersion, "current", lambda self: False)
    with pytest.raises(ValueError, match="版本"), pdf_input.private_parse(a, first.path):
        vlm.document_captions(first, [pages.page], None, enhance=True)
    assert not pages.ask.called


def test_prepaid_timeout_and_missing_configuration(catalog, pages):
    api, _ = catalog
    seen = []
    for key, outcome in (("none", None), ("fault", TimeoutError()), ("later", "unexpected")):
        candidate, version = scope(api, key)

        def paid(_, result=outcome, task=key):
            seen.append(task)
            assert catalog[1].execute("SELECT used_slots FROM catalog_caption_budget").fetchone() == (1,)
            if isinstance(result, Exception):
                raise result
            return result

        pages.ask.side_effect = paid
        with pdf_input.private_parse(candidate, version.path):
            assert not vlm.document_captions(version, [pages.page], None, enhance=True)
    assert seen == ["none", "fault"]


def test_authority_failure_stops_before_request(catalog, pages):
    from job_state import Pending

    api, memory = catalog
    candidate, version = scope(api, "item")
    hit = memory.interrupt_once("after UPDATE catalog_caption_budget", TimeoutError())
    with pytest.raises(Pending), pdf_input.private_parse(candidate, version.path):
        vlm.document_captions(version, [pages.page], None, enhance=True)
    hit.assert_called_once()
    pages.ask.assert_not_called()
