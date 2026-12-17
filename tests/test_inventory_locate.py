"""A current native label cannot substitute for an inventory slice."""

import json
from unittest.mock import Mock

import pytest

import book_view
import ingest_pdf
import store
from source_identity import digest
from tests import test_answer_evidence as p
from tests import test_page_continuity as pc

lab, desk, source_page = pc.lab, pc.desk, pc.page


@pytest.fixture
def page(source_page, monkeypatch):
    monkeypatch.setattr(book_view, "load_chunks", lambda: source_page.chunks)
    return source_page


@pytest.mark.parametrize("first_id", [1, 901])
def test_locate_validates_inventory_even_with_matching_id(page, first_id):
    pc.legacy(page, first_id)
    page.raw = pc.BOTH
    for row, expected in zip(page.chunks[:2], [0, 601], strict=True):
        loc = book_view.book_locate("A", row["id"])
        assert (loc["start"], loc["end"]) == (expected, expected + 600)
        assert page.raw[loc["start"]:loc["end"]] == row["text"]
    page.raw *= 2
    with pytest.raises(KeyError):
        book_view.book_locate("A", page.chunks[0]["id"])


@pytest.mark.parametrize("change", ["version", "missing", "text", "duplicated"])
def test_locate_rejects_mismatched_stock(page, change):
    page.chunks = []
    ingest_pdf._append_page(page.chunks, "A", 3, pc.SINGLE)
    assert book_view.book_locate("A", "A_001")["start"] == 0
    if change == "version":
        page.raw += "更"
    elif change == "missing":
        page.chunks[0]["page"] = 1
    elif change == "text":
        page.chunks[0]["text"] += "改"
    else:
        page.chunks.append(dict(page.chunks[0]))
    with pytest.raises(KeyError):
        book_view.book_locate("A", "A_001")


def test_cold_absence_native_only_context_keeps_catalog(monkeypatch):
    cache = Mock()
    cache.stat.side_effect = cache.read_text.side_effect = FileNotFoundError
    monkeypatch.setattr(store, "_CACHE_FILE", cache)
    monkeypatch.setattr(store, "_chunks", None)
    monkeypatch.setattr(book_view, "_load_units", lambda name: [(3, p.A["text"])])
    for name in ("_signature", "_write_disk", "ingest_path"):
        monkeypatch.setattr(store, name, Mock(side_effect=AssertionError))
    load = Mock(return_value=[dict(p.A), dict(p.EXTRA)])
    monkeypatch.setattr(store, "load_chunks", load)
    assert book_view.book_locate("A", "A_001")["start"] == 0
    with pytest.raises(KeyError):
        book_view.book_locate("A", "A_901")
    load.assert_not_called()
    context = book_view.book_context("A", "A_001")
    assert context["focus_text"] == p.A["text"]
    assert context["after"][0]["id"] == p.EXTRA["id"]
    load.assert_called_once_with()
    cache.stat.side_effect = cache.read_text.side_effect = PermissionError
    with pytest.raises(KeyError):
        book_view.book_locate("A", "A_001")


DOC = "synthetic.pdf"
CID = f"{DOC}_002"


def stock(text):
    rows = []
    ingest_pdf._append_page(rows, DOC, 3, text)
    return rows


def record(rows):
    files = [("shelf/" + DOC, 777, 20), (digest("caption policy"), 0, 0)]
    signature = store._sig_json((files, store._code_signature(), store._env_signature()))
    return dict(sig=signature, chunks=rows)


@pytest.fixture
def inventory(monkeypatch):
    monkeypatch.setenv("FINRAG_PDF_TABLES", "0")
    monkeypatch.setenv("FINRAG_CHUNK_MODE", "fixed")
    monkeypatch.setenv("FINRAG_CHUNK_SIZE", "600")
    monkeypatch.setenv("FINRAG_CHUNK_OVERLAP", "80")
    for name in ("_signature", "_data_signature", "_write_disk", "ingest_path", "list_data_files", "load_chunks"):
        monkeypatch.setattr(store, name, Mock(side_effect=AssertionError))
    units = Mock(return_value=[(3, pc.BOTH)])
    monkeypatch.setattr(book_view, "_load_units", units)
    cache = Mock()
    monkeypatch.setattr(store, "_CACHE_FILE", cache)
    monkeypatch.setattr(store, "_chunks", None)
    monkeypatch.setattr(store, "_sig", None)
    yield cache, units
    units.assert_called_once_with(DOC)
    for name in ("_signature", "_data_signature", "_write_disk", "ingest_path", "list_data_files", "load_chunks"):
        getattr(store, name).assert_not_called()


def legacy_rows():
    return [{key: val for key, val in c.items() if key != "page_span"} for c in stock(pc.SINGLE)]


@pytest.mark.parametrize("state", ["warm", "cold", "replaced"])
def test_current_inventory_wins_even_when_number_is_native(inventory, state):
    cache, _ = inventory
    old = stock(pc.SINGLE)
    current = legacy_rows()
    cache.read_text.return_value = json.dumps(record(current))
    if state != "cold":
        store._chunks = old if state == "replaced" else current
        store._sig = record(store._chunks)["sig"]
    spot = book_view.book_locate(DOC, CID)
    assert (spot["start"], spot["end"]) == (601, 1201)
    assert pc.BOTH[spot["start"]:spot["end"]] == current[1]["text"]


@pytest.mark.parametrize("warm", [False, True])
def test_retired_pdf_cache_is_not_authority_for_current_native_page(inventory, warm):
    cache, units = inventory
    current = pc.SINGLE.replace("甲", "丙")
    assert len(current) == len(pc.SINGLE)
    units.return_value = [(3, current)]
    old = stock(pc.SINGLE)
    if warm:
        store._chunks, store._sig = old, record(old)["sig"]
    cache.read_text.return_value = json.dumps(record(old))
    spot = book_view.book_locate(DOC, f"{DOC}_001")
    assert (spot["start"], spot["end"]) == (0, 600)
    assert spot["preview"] == current[:160] + "…"


@pytest.mark.parametrize("fault", ["error", "invalid", "lost", "wrong", "bad_seal", "duplicate", "version", "unknown"])
def test_bad_inventory_is_not_absence(inventory, fault):
    cache, _ = inventory
    packet = record(stock(pc.SINGLE))
    if fault == "error":
        cache.read_text.side_effect = PermissionError
    elif fault == "lost":
        packet["chunks"].pop()
        packet["sig"] = []
    elif fault == "wrong":
        packet["sig"][0].pop(0)
    elif fault == "bad_seal":
        packet["chunks"][0]["text"] += "改"
    elif fault == "duplicate":
        packet["chunks"].append(dict(packet["chunks"][0]))
    elif fault == "version":
        packet["chunks"][1] = stock(pc.BOTH)[1]
    elif fault == "unknown":
        packet["chunks"] = legacy_rows()
        packet["chunks"][1]["text"] = "版本无法确认"
    cache.read_text.return_value = "{" if fault == "invalid" else json.dumps(packet)
    with pytest.raises(KeyError):
        book_view.book_locate(DOC, CID)


@pytest.mark.parametrize("corrupt", ["index", "flags", "code", "unreadable_page"])
def test_unconfirmed_snapshot_must_not_retire_by_guess(inventory, corrupt):
    cache, units = inventory
    packet = record(stock(pc.SINGLE))
    files, code, flags = packet["sig"]
    if corrupt == "index":
        files[0][1] = None
    elif corrupt == "flags":
        flags.append(["FINRAG_PDF_TABLES", "0"])
    elif corrupt == "code":
        code[0].pop()
    else:
        units.return_value = [(3, " " * 30)]
    cache.read_text.return_value = json.dumps(packet)
    with pytest.raises(KeyError):
        book_view.book_locate(DOC, CID)


def test_stale_cache_cannot_replace_an_unrelated_page(inventory):
    cache, units = inventory
    rows = stock(pc.SINGLE)
    ingest_pdf._append_page(rows, DOC, 4, "补充材料")
    cache.read_text.return_value = json.dumps(record(rows))
    units.return_value = [(3, pc.BOTH), (4, "补充材料")]
    with pytest.raises(KeyError):
        book_view.book_locate(DOC, rows[-1]["id"])
