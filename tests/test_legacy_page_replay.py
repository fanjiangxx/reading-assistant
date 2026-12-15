"""Old PDF rows can witness a current interval, without publishing a new index."""

import json
from contextlib import contextmanager
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

import book_view
import ingest_pdf
import store
import vlm_caption
from tests.test_page_continuity import BOTH

DOC = "observatory.pdf"
CID = DOC + "_002"


def old_packet(raw, name=DOC):
    files = [("shelf/" + name, 981, 111), (vlm_caption._policy(), 0, 0)]
    code = [(key, size, timestamp + 1) for key, size, timestamp in store._code_signature()]
    signature = store._sig_json((files, code, store._env_signature()))
    rows = [dict(id=f"{name}_{i:03d}", doc_id=name, page=3, text=s, kind="text")
            for i, s in enumerate(ingest_pdf.split_pieces(raw), 1)]
    return dict(sig=signature, chunks=rows)


@pytest.fixture
def shelf(monkeypatch):
    for key, value in dict(CHUNK_MODE="fixed", CHUNK_SIZE="600", CHUNK_OVERLAP="80", PDF_TABLES="off").items():
        monkeypatch.setenv("FINRAG_" + key, value)
    state = SimpleNamespace(text=BOTH, ocr=False, reads=0, disk=Mock())

    @contextmanager
    def pages(path, *, captions, enhance):
        assert path.name == DOC
        assert not enhance
        state.reads += 1
        yield [(None, ("", False)), (None, ("", False)), (None, (state.text, state.ocr))]

    monkeypatch.setattr(book_view, "resolve_book_path", lambda name: Path(name))
    monkeypatch.setattr(book_view, "pdf_pages", pages)
    for attr in ("_published", "_chunks", "_sig"):
        monkeypatch.setattr(store, attr, None)
    monkeypatch.setattr(store, "_CACHE_FILE", state.disk)
    blocked = Mock(side_effect=AssertionError("unexpected acquisition"))
    for name in ("load_chunks", "_signature", "_data_signature", "_write_disk",
                 "ingest_path", "list_data_files", "caption_version"):
        monkeypatch.setattr(store, name, blocked)
    yield state
    blocked.assert_not_called()
    state.disk.write_text.assert_not_called()
    state.disk.replace.assert_not_called()


def publish(shelf, packet, warm=False):
    if warm:
        store._sig = packet["sig"]
        store._chunks = packet["chunks"]
        shelf.disk.stat.side_effect = FileNotFoundError
    else:
        shelf.disk.read_text.return_value = json.dumps(packet, ensure_ascii=False)


@pytest.mark.parametrize("warm", [True, False])
@pytest.mark.parametrize("overlap", [0, 80])
@pytest.mark.parametrize("unicode_text", [False, True])
def test_legacy_current_interval_only(shelf, monkeypatch, warm, overlap, unicode_text):
    monkeypatch.setenv("FINRAG_CHUNK_OVERLAP", str(overlap))
    if unicode_text:
        shelf.text = BOTH[:519] + "鲸🐋e\u0301\n" + BOTH[520:]
    packet = old_packet(shelf.text)
    other = old_packet("无关页" * 1600, "other.pdf")
    packet["sig"][0].extend(other["sig"][0])
    packet["chunks"].extend(other["chunks"])
    snapshot = deepcopy(packet)
    publish(shelf, packet, warm)
    monkeypatch.setenv("FINRAG_PDF_TABLES", "OFF")
    for _ in range(2):
        loc = book_view.book_locate(DOC, CID)
        start, end = loc["start"] - 4, loc["end"] - 4
        assert (loc["page"], start, end) == (3, 600 - overlap, 1200 - overlap)
        assert shelf.text[start:end] == packet["chunks"][1]["text"]
        assert loc["preview"] == shelf.text[start:start + 160] + "…"
    assert shelf.reads == 2
    assert shelf.disk.read_text.call_count == (0 if warm else 2)
    assert packet == snapshot
    assert store._chunks is (packet["chunks"] if warm else None)
    assert store._sig is (packet["sig"] if warm else None)


def damage_rows(rows, fault):
    if fault in {"missing_first", "missing_tail"}:
        rows.pop(0 if fault == "missing_first" else -1)
    elif fault == "hole":
        rows[0]["id"] = DOC + "_999"
    elif fault == "duplicate":
        rows.append(rows[0])
    elif fault == "swapped":
        rows.reverse()
    elif fault == "same_id":
        rows[1]["text"] = rows[0]["text"]
    elif fault == "first_changed":
        rows[0]["text"] += "变"
    elif fault == "different_doc":
        rows[0]["doc_id"] = "other.pdf"
    elif fault == "missing_page":
        rows[0].pop("page")
    elif fault == "wrong_page":
        rows[0]["page"] = 4
    elif fault == "invalid_type":
        rows[0]["page"] = True
    elif fault == "other_kind":
        rows[0]["kind"] = "ocr"
    elif fault == "mixed_format":
        rows[0]["page_span"] = {}
    elif fault == "unknown_field":
        rows[0]["offset"] = 0
    elif fault == "no_kind":
        rows[0].pop("kind")


def damage_signature(sig, fault):
    files, code, flags = sig
    if fault == "bad_code":
        code.pop()
    elif fault == "bad_flags":
        flags.pop()
    elif fault == "unpaired":
        files.pop()
    elif fault == "bad_pair":
        files[1][1] = 5
    elif fault == "other_policy":
        files[1][0] = "0" * 64
    elif fault == "duplicate_pair":
        files.append(files[1])
    elif fault == "other_doc":
        files[0][0] = "shelf/other.pdf"


@pytest.mark.parametrize("fault", [
    "outside", "inside", "missing_first", "missing_tail", "hole", "duplicate", "repeated_text", "swapped",
    "same_id", "first_changed", "different_doc", "missing_page", "wrong_page", "invalid_type",
    "other_kind", "mixed_format", "unknown_field", "no_kind", "ocr_now", "bad_code", "bad_flags",
    "unpaired", "bad_pair", "other_policy", "duplicate_pair", "other_doc", "different_cut",
    "table", "recursive", "unrecognized", "uncovered_blank", "damaged", "io_error",
])
def test_cannot_replay_incomplete_or_changed_page(shelf, monkeypatch, fault):
    if fault in {"table", "recursive", "unrecognized"}:
        key, value = {"table": ("PDF_TABLES", "on"), "recursive": ("CHUNK_MODE", "recursive"),
                      "unrecognized": ("CHUNK_MODE", "unexpected")}[fault]
        monkeypatch.setenv("FINRAG_" + key, value)
    if fault == "uncovered_blank":
        shelf.text = " " * 600 + BOTH
    if fault == "repeated_text":
        shelf.text = BOTH + BOTH[520:1120]
    packet = old_packet(shelf.text)
    damage_signature(packet["sig"], fault)
    damage_rows(packet["chunks"], fault)
    if fault in {"outside", "inside"}:
        at = 40 if fault == "outside" else 700
        shelf.text = shelf.text[:at] + "改" + shelf.text[at + 1:]
    elif fault == "ocr_now":
        shelf.ocr = True
    elif fault == "different_cut":
        monkeypatch.setenv("FINRAG_CHUNK_OVERLAP", "0")
    publish(shelf, packet)
    if fault == "damaged":
        shelf.disk.read_text.return_value = "{"
    elif fault == "io_error":
        shelf.disk.read_text.side_effect = OSError
    with pytest.raises(KeyError):
        book_view.book_locate(DOC, CID)
    assert shelf.reads == 1
    assert store._chunks is None


def test_historical_position_never_upgrades_retrieval_or_overrules_current(shelf):
    packet = old_packet(BOTH)
    publish(shelf, packet, True)
    assert book_view.book_locate(DOC, CID)["start"] == 524
    current = deepcopy(packet)
    current["sig"][1] = [list(stamp) for stamp in store._code_signature()]
    shelf.disk.is_file.return_value = True
    shelf.disk.read_text.return_value = json.dumps(packet)
    assert store._read_disk(current["sig"]) is None
    shelf.text = BOTH[:700] + "换" + BOTH[701:]
    current["chunks"] = []
    ingest_pdf._append_page(current["chunks"], DOC, 3, shelf.text, "text")
    shelf.disk.stat.side_effect = None
    publish(shelf, current)
    loc = book_view.book_locate(DOC, CID)
    assert (loc["start"], loc["end"]) == (524, 1124)
    assert shelf.text[520:1120] != packet["chunks"][1]["text"]
    assert store._chunks is packet["chunks"]
    assert store._sig is packet["sig"]


def test_source_must_be_visible_before_legacy_lookup(shelf, monkeypatch):
    publish(shelf, old_packet(BOTH))
    monkeypatch.setattr(book_view, "resolve_book_path", lambda name: None)
    with pytest.raises(FileNotFoundError):
        book_view.book_locate(DOC, CID)
    assert shelf.reads == 0
    shelf.disk.read_text.assert_not_called()
