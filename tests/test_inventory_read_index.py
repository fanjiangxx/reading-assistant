"""Published inventories and proof of a historical location have separate lifetimes."""

import json
from copy import deepcopy
from unittest.mock import Mock

import pytest

import book_view
import ingest_pdf
import store
from source_identity import digest
from tests.test_page_continuity import BOTH, SINGLE

DOC = "laboratory.pdf"
CID = DOC + "_002"


class Counted(list):
    visited = 0

    def __iter__(self):
        for value in super().__iter__():
            self.visited += 1
            yield value


def packet(text=BOTH, page=3, historical=False, others=0):
    rows, files = Counted(), Counted()
    for n in range(others + 1):
        name = f"other{n}.pdf" if n else DOC
        files.extend([("shelf/" + name, 4096, 101), (digest("policy"), 0, 0)])
        ingest_pdf._append_page(rows, name, page, text if not n else "远" * 4600)
    code = store._code_signature()
    if historical:
        code = tuple((k, size, stamp + 1) for k, size, stamp in code)
    return (files, code, store._env_signature()), rows


@pytest.fixture
def shelf(monkeypatch):
    for flag, value in dict(CHUNK_MODE="fixed", CHUNK_SIZE=600, CHUNK_OVERLAP=80, PDF_TABLES=0).items():
        monkeypatch.setenv("FINRAG_" + flag, str(value))
    disk = Mock()
    disk.stat.side_effect = FileNotFoundError
    monkeypatch.setattr(store, "_CACHE_FILE", disk)
    monkeypatch.setattr(store, "_sig", None)
    monkeypatch.setattr(store, "_chunks", None)
    units = Mock(side_effect=lambda doc: [(3, BOTH)] if doc == DOC else pytest.fail("other book"))
    monkeypatch.setattr(book_view, "_load_units", units)
    blocked = ("_data_signature", "_write_disk", "list_data_files", "ingest_path", "caption_version")
    for fn in blocked:
        monkeypatch.setattr(store, fn, Mock(side_effect=AssertionError(fn)))
    yield disk
    store.clear_chunks()
    for fn in blocked:
        getattr(store, fn).assert_not_called()


def locate():
    spot = book_view.book_locate(DOC, CID)
    start, end = spot["start"], spot["end"]
    assert spot["preview"] == BOTH[start:start + 160] + "…"
    return start, end


def provide(disk, data, warm):
    sig, rows = data
    if warm:
        store._sig, store._chunks = sig, rows
    else:
        disk.stat.side_effect = None
        disk.read_text.return_value = json.dumps(dict(sig=sig, chunks=rows))


@pytest.mark.parametrize("warm", [True, False])
@pytest.mark.parametrize("overlap", [0, 80])
@pytest.mark.parametrize("tables", ["0", "1"])
def test_parser_stat_change_only_proves_location(shelf, monkeypatch, warm, overlap, tables):
    monkeypatch.setenv("FINRAG_CHUNK_OVERLAP", str(overlap))
    monkeypatch.setenv("FINRAG_PDF_TABLES", tables)
    historical = packet(historical=True)
    provide(shelf, historical, warm)
    memory_before = deepcopy((store._chunks, store._sig))
    assert locate() == (600 - overlap, 1200 - overlap)
    assert (store._chunks, store._sig) == memory_before
    shelf.is_file.return_value = True
    assert store._read_disk(store._sig_json(packet()[0])) is None


@pytest.mark.parametrize("fault", [
    "second", "order", "repeat", "different_page", "version", "duplicate", "owner",
    "unsealed", "setting", "mixed", "legacy_ambiguous", "setting_order", "wrong_cut",
])
@pytest.mark.parametrize("warm", [False, True])
def test_unproved_coordinates_do_not_retire_or_grant(shelf, monkeypatch, warm, fault):
    old = fault in {"version", "unsealed", "setting", "wrong_cut"}
    sig, rows = packet(text=SINGLE if fault in {"version", "second"} else BOTH, historical=old)
    index, code, flags = sig
    if fault == "second":
        index.append(index[1])
    elif fault == "order":
        code = code[::-1]
    elif fault == "repeat":
        index.extend(index[:])
    elif fault == "different_page":
        _, rows = packet(page=5)
    elif fault == "duplicate":
        rows.append(dict(rows[1]))
    elif fault == "owner":
        rows[1]["doc_id"] = "other.pdf"
    elif fault == "unsealed":
        for row in rows:
            row.pop("page_span")
    elif fault == "setting":
        monkeypatch.setenv("FINRAG_CHUNK_OVERLAP", "0")
    elif fault == "setting_order":
        flags = flags[::-1]
    elif fault == "wrong_cut":
        with monkeypatch.context() as former:
            former.setenv("FINRAG_CHUNK_OVERLAP", "0")
            _, rows = packet()
    elif fault == "mixed":
        rows[1] = packet(text=SINGLE)[1][1]
    elif fault == "legacy_ambiguous":
        for row in rows:
            row.pop("page_span")
        rows[1]["text"] = BOTH[:10]
        monkeypatch.setattr(book_view, "_load_units", lambda doc: [(3, BOTH + BOTH)])
    provide(shelf, ((index, code, flags), rows), warm)
    with pytest.raises(KeyError):
        locate()


@pytest.mark.parametrize("state", ["off", "OFF", "Off", "1", "ON"])
def test_retirement_uses_ingestion_table_semantics(shelf, monkeypatch, state):
    monkeypatch.setenv("FINRAG_PDF_TABLES", state)
    provide(shelf, packet(text=SINGLE), False)
    if ingest_pdf._pdf_tables_enabled():
        with pytest.raises(KeyError):
            locate()
    else:
        assert locate() == (520, 1120)


@pytest.mark.parametrize("others", [1, 100])
def test_published_once_repeated_reads_only_touch_target(shelf, monkeypatch, others):
    sig, rows = packet(others=others)
    files = sig[0]
    monkeypatch.setattr(store, "_signature", Mock(return_value=sig))
    monkeypatch.setattr(store, "_read_disk", Mock(return_value=rows))
    assert store.load_chunks() is rows
    before = rows.visited, files.visited
    samples = []
    for _ in range(3):
        assert locate() == (520, 1120)
        samples.append((rows.visited - before[0], files.visited - before[1]))
    print("row/file visits", len(rows), len(files), before, samples)
    assert samples == [(0, 0)] * 3
    assert store._signature.call_count == store._read_disk.call_count == 1
    shelf.read_text.assert_not_called()
    assert not any(r["doc_id"] == DOC for r in store.drop_doc_from_cache(DOC))
    with pytest.raises(KeyError):
        locate()
    store.clear_chunks()
    monkeypatch.setenv("FINRAG_CHUNK_OVERLAP", "0")
    fresh_sig, fresh = packet()
    store._signature.return_value = fresh_sig
    store._read_disk.return_value = fresh
    assert store.load_chunks() is fresh
    assert locate() == (600, 1200)


def test_current_disk_overrides_historical_memory_only_for_location(shelf):
    historical = packet(historical=True)
    provide(shelf, historical, True)
    sig, rows = packet(text=SINGLE)
    for row in rows:
        row.pop("page_span")
    provide(shelf, (sig, rows), False)
    assert locate() == (601, 1201)
    assert store._chunks is historical[1]
    assert store._sig is historical[0]
    shelf.read_text.assert_called_once()


def test_table_flag_case_does_not_change_position_or_promote_the_index(shelf, monkeypatch):
    monkeypatch.setenv("FINRAG_PDF_TABLES", "off")
    old = packet()
    provide(shelf, old, False)
    monkeypatch.setenv("FINRAG_PDF_TABLES", "OFF")
    assert locate() == (520, 1120)
    shelf.is_file.return_value = True
    assert store._read_disk(store._sig_json(packet()[0])) is None
    monkeypatch.setenv("FINRAG_PDF_TABLES", "on")
    with pytest.raises(KeyError):
        locate()


def test_registered_layout_changed_after_acquisition(shelf, monkeypatch):
    provide(shelf, packet(), True)
    assert locate() == (520, 1120)
    monkeypatch.setattr(store, "_CODE_FILES", store._CODE_FILES[:-1])
    with pytest.raises(KeyError):
        locate()


def test_prior_signature_needs_an_unambiguous_source(shelf, monkeypatch):
    text = "循环" * 680
    monkeypatch.setattr(book_view, "_load_units", lambda doc: [(3, text)])
    provide(shelf, packet(text=text, historical=True), False)
    with pytest.raises(KeyError):
        book_view.book_locate(DOC, CID)


def test_same_label_in_another_page_is_not_its_current_native_slice(shelf, monkeypatch):
    monkeypatch.setattr(book_view, "_load_units", lambda doc: [(2, BOTH), (3, BOTH)])
    provide(shelf, packet(historical=True), False)
    with pytest.raises(KeyError):
        locate()
