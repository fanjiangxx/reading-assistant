"""The same normalized PDF page may have different chunk numbering."""

import json
from copy import deepcopy
from pathlib import Path
from unittest.mock import Mock

import pytest

import book_view
import ingest_pdf
import store
from source_identity import digest
from tests.test_page_continuity import BOTH, SINGLE

DOC = "inventory.pdf"
CID = DOC + "_002"


def snapshot(page=BOTH, doc=DOC):
    chunks = []
    ingest_pdf._append_page(chunks, doc, 3, page)
    files = [(str(Path("shelf") / doc), 880, 300), (digest("policy"), 0, 0)]
    return (tuple(files), store._code_signature(), store._env_signature()), chunks


def install(cache, warm=None, disk=None):
    store._sig, store._chunks = warm or (None, None)
    if disk:
        sig, rows = disk
        cache.read_text.return_value = json.dumps(dict(sig=store._sig_json(sig), chunks=rows))
    else:
        cache.stat.side_effect = FileNotFoundError


@pytest.fixture
def memory(monkeypatch):
    monkeypatch.setenv("FINRAG_CHUNK_MODE", "fixed")
    monkeypatch.setenv("FINRAG_CHUNK_SIZE", "600")
    monkeypatch.setenv("FINRAG_CHUNK_OVERLAP", "80")
    monkeypatch.setenv("FINRAG_PDF_TABLES", "0")
    monkeypatch.setattr(store, "_chunks", None)
    monkeypatch.setattr(store, "_sig", None)
    cache = Mock()
    monkeypatch.setattr(store, "_CACHE_FILE", cache)

    def units(name):
        assert name == DOC
        return [(3, BOTH)]

    monkeypatch.setattr(book_view, "_load_units", units)
    blocked = ("_signature", "_data_signature", "load_chunks", "ingest_path", "_write_disk",
               "list_data_files", "caption_version")
    for name in blocked:
        monkeypatch.setattr(store, name, Mock(side_effect=AssertionError(name)))
    yield cache
    for name in blocked:
        getattr(store, name).assert_not_called()


def locate():
    spot = book_view.book_locate(DOC, CID)
    return spot["start"], spot["end"]


@pytest.mark.parametrize(("initial", "live"), [(80, 0), (0, 80)])
def test_stock_is_bound_to_live_split(memory, monkeypatch, initial, live):
    monkeypatch.setenv("FINRAG_CHUNK_OVERLAP", str(initial))
    before = snapshot()
    monkeypatch.setenv("FINRAG_CHUNK_OVERLAP", str(live))
    current = snapshot()
    install(memory, before, current)
    frozen = deepcopy(before)
    assert before[1][1]["page_span"]["version"] == current[1][1]["page_span"]["version"]
    assert store._read_disk(store._sig_json(current[0])) == current[1]
    memory.read_text.reset_mock()
    hot = locate()
    assert (store._sig, store._chunks) == frozen
    install(memory, disk=current)
    cold = locate()
    assert memory.read_text.call_count == 2
    assert hot == cold == (600-live, 1200-live)
    assert BOTH[slice(*hot)] == current[1][1]["text"]


def test_hot_same_version_never_loads_disk(memory):
    current = snapshot()
    install(memory, current, current)
    for _ in range(3):
        assert locate() == (520, 1120)
    memory.read_text.assert_not_called()


@pytest.mark.parametrize("field", ["parser", "setting", "coordinate"])
def test_old_or_unproven_memory_needs_current_disk(memory, field):
    sig, rows = snapshot()
    code = list(sig[1])
    flags = list(sig[2])
    if field == "parser":
        name, size, stamp = code[0]
        code[0] = (name, size, stamp + 1)
    elif field == "setting":
        flags.pop()
    else:
        rows[1]["page_span"]["start"] += 1
    invalid = ((sig[0], tuple(code), tuple(flags)), rows)
    current = snapshot(SINGLE)
    for row in current[1]:
        row.pop("page_span")
    install(memory, invalid, current)
    assert locate() == (601, 1201)
    memory.read_text.assert_called_once()


@pytest.mark.parametrize("side", ["disk", "memory"])
@pytest.mark.parametrize("issue", [
    "missing_parser", "unrelated", "duplicate", "wrong_type", "no_setting", "no_tables", "setting_type",
    "wrong_owner", "non_string", "misowned", "only_other", "missing_work", "mismatched_code",
])
def test_unknown_is_never_an_absent_inventory(memory, issue, side):
    sig, rows = snapshot(SINGLE)
    index, code, flags = store._sig_json(sig)
    if issue == "missing_parser":
        code.pop()
    elif issue == "unrelated":
        code[:] = [["irrelevant.py", 1, 1]]
    elif issue == "duplicate":
        code[-1] = code[0]
    elif issue == "wrong_type":
        code[0][1] = True
    elif issue == "no_setting":
        flags.pop()
    elif issue == "no_tables":
        flags = [pair for pair in flags if pair[0] != "FINRAG_PDF_TABLES"]
    elif issue == "setting_type":
        flags[0][1] = 42
    elif issue == "mismatched_code":
        code[-1][-1] += 1
    elif issue == "missing_work":
        rows.pop()
    else:
        other, extra = snapshot(doc="additional.pdf")
        index = other[0]
        if issue != "only_other":
            rows[1]["doc_id"] = {"wrong_owner": None, "non_string": 1, "misowned": "additional.pdf"}[issue]
            extra.append(rows[1])
        rows = extra
    bad = ((index, code, flags), rows)
    install(memory, **{"warm" if side == "memory" else "disk": bad})
    with pytest.raises(KeyError):
        locate()


@pytest.mark.parametrize("when", ["capture", "live"])
def test_partial_code_signature_on_stat_error(memory, monkeypatch, when):
    original = Path.stat
    target = store._ROOT / store._CODE_FILES[0]

    def fail(path, *args, **kwargs):
        if path == target:
            raise PermissionError
        return original(path, *args, **kwargs)

    old = snapshot(SINGLE)
    if when == "capture":
        with monkeypatch.context() as capture:
            capture.setattr(Path, "stat", fail)
            old = snapshot(SINGLE)
            assert len(old[0][1]) < len(store._CODE_FILES)
    else:
        monkeypatch.setattr(Path, "stat", fail)
    install(memory, disk=old)
    with pytest.raises(KeyError):
        locate()


@pytest.mark.parametrize("on_disk", [False, True])
def test_old_split_with_mixed_signature(memory, monkeypatch, on_disk):
    with monkeypatch.context() as previous:
        previous.setenv("FINRAG_CHUNK_OVERLAP", "0")
        _, rows = snapshot()
    current = snapshot()
    install(memory, (current[0], rows), current if on_disk else None)
    if on_disk:
        assert locate() == (520, 1120)
        memory.read_text.assert_called_once()
    else:
        with pytest.raises(KeyError):
            locate()


@pytest.mark.parametrize("fault", ["profile", "companion", "flags", "owner", "duplicated"])
def test_unknown_resident_and_retired_disk_do_not_prove_absence(memory, fault):
    sig, rows = snapshot(SINGLE)
    index, code, flags = store._sig_json(sig)
    if fault == "profile":
        code.pop()
    elif fault == "companion":
        index.pop()
    elif fault == "flags":
        flags[-1] = flags[0]
    elif fault == "owner":
        rows[1]["doc_id"] = "additional.pdf"
    else:
        index.append(index[0])
    install(memory, ((index, code, flags), rows), snapshot(SINGLE))
    with pytest.raises(KeyError):
        locate()


def test_live_keys_are_defined_by_writer(memory, monkeypatch):
    current = snapshot()
    monkeypatch.setattr(store, "_ENV_KEYS", (*store._ENV_KEYS, "NEW_SPLIT_FLAG"))
    install(memory, current, snapshot())
    assert locate() == (520, 1120)
    memory.read_text.assert_called_once()


def test_unpaired_resident_signature_is_not_absence(memory):
    install(memory)
    store._sig, _ = snapshot()
    with pytest.raises(KeyError):
        locate()


def test_same_partial_profile_in_both_snapshots_is_unknown(memory, monkeypatch):
    original = Path.stat
    target = store._ROOT / store._CODE_FILES[-1]

    def fail(path, *args, **kwargs):
        if path == target:
            raise PermissionError
        return original(path, *args, **kwargs)

    monkeypatch.setattr(Path, "stat", fail)
    incomplete = snapshot()
    install(memory, incomplete, incomplete)
    with pytest.raises(KeyError):
        locate()
