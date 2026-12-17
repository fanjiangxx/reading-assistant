"""评测入口只接合成题；文件、索引、模型与输出均由记录器代替。"""

import io
import json
import os
import sys
from concurrent.futures import Future
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import Mock

import pytest

import bm25_store
import ingest_pdf
import ocr
import pdf_preview
import reindex
import store
import table_calc
import vector_store
import vlm_caption
from eval import isolated_index as iso
from eval import run_chunk_ablation as chunk
from eval import run_office_struct as office

A = {"id": "one", "doc_id": "a.docx", "question": "合成数值？", "category": "value",
     "source_page": 1, "type": "numeric", "gold_answer": "72"}
B = dict(A, id="two", doc_id="b.pptx")


@pytest.fixture
def shared(monkeypatch):
    calls = Mock()
    calls.read.return_value = [{"doc_id": A["doc_id"]}]
    calls.write.return_value = {"added_chunks": 1}
    calls.answer.return_value = {"answer": "72 [x p.1]"}
    monkeypatch.setattr(Path, "mkdir", lambda *_a, **_kw: None)
    monkeypatch.setattr(Path, "open", lambda *_a, **_kw: io.StringIO())
    monkeypatch.setattr(Path, "write_text", lambda *_a, **_kw: None)
    monkeypatch.setattr(Path, "read_text", lambda *_a, **_kw: json.dumps([A]))
    monkeypatch.setattr(Path, "read_bytes", lambda *_: json.dumps([A]).encode())
    monkeypatch.setattr(Path, "unlink", calls.unlink)
    monkeypatch.setattr("shutil.rmtree", calls.wipe)
    monkeypatch.setattr("shutil.copyfile", calls.copy)
    for module, attr, spy in (
        (reindex, "upsert_document", calls.write), (reindex, "remove_document", calls.delete),
        (store, "load_chunks", calls.read), (store, "clear_chunks", calls.clear),
        (bm25_store, "reset_bm25", calls.reset), (bm25_store, "ensure_bm25", calls.sparse),
        (vector_store, "ensure_indexed", calls.index), (office, "remove_document", calls.delete),
        (office, "upsert_document", calls.write), (office, "load_chunks", calls.read),
    ):
        monkeypatch.setattr(module, attr, spy, raising=False)
    monkeypatch.setattr("pipeline.run_once", calls.answer)
    monkeypatch.setattr(chunk, "ranked_result", lambda *_: dict(hit=True, reason="", hits=[]))
    monkeypatch.setattr(sys, "argv", ["eval"])
    return calls


def test_preexisting_office_sample_never_deleted_or_used(shared, monkeypatch):
    monkeypatch.setattr(iso, "_ROOT", SOURCE.parent)
    monkeypatch.setattr(office, "FIXTURES", iso._ROOT / "data")
    try:
        with pytest.raises(ValueError, match="评测目录"):
            office.main()
    finally:
        assert shared.delete.call_count == 0
        assert shared.mock_calls == []


@pytest.mark.parametrize("cli", [True, False])
def test_chunk_without_private_corpus_never_touches_shared_index(shared, cli):
    try:
        call = chunk.main if cli else lambda: chunk.run_one_config(**chunk.DEFAULT_CONFIGS[0], items=[A], k=1)
        with pytest.raises(ValueError, match="独立评测"):
            call()
    finally:
        assert shared.mock_calls == []


@pytest.mark.parametrize("rel", ["data", "data/uploads", "data/previews", "chroma_db", ".", "eval/runs"])
def test_production_source_or_parent_never_reaches_executor(monkeypatch, rel):
    monkeypatch.setattr(iso, "_ROOT", SOURCE.parent)
    monkeypatch.setattr(iso, "_RUNS", iso._ROOT / "eval" / "runs")
    reject = Mock(side_effect=AssertionError("started"))
    monkeypatch.setattr(iso, "ProcessPoolExecutor", reject)
    with pytest.raises(ValueError, match="评测"):
        iso.run_isolated(iso._ROOT / rel, object())
    reject.assert_not_called()


SOURCE = Path("synthetic").absolute() / "corpus"
RUNS = SOURCE.parent / "results"


@pytest.fixture
def sandbox(monkeypatch, shared):
    state = NS(paths=[], outputs=[], selected=[], builds=[], fail=None, exit_error=False)
    monkeypatch.setattr(iso, "_RUNS", RUNS)
    monkeypatch.setattr(office, "FIXTURES", SOURCE)
    monkeypatch.setattr(Path, "is_dir", lambda p: p == SOURCE)
    monkeypatch.setattr(Path, "walk", lambda p, **kw: iter([(p, [], ["a.docx", "b.pptx"])]))
    monkeypatch.setattr(Path, "is_file", lambda p: p.parent == SOURCE)
    monkeypatch.setattr(Path, "read_text", lambda *_a, **_kw: json.dumps([A, B]))
    monkeypatch.setattr(Path, "write_text", lambda path, *_a, **_kw: state.outputs.append(path))
    monkeypatch.setattr(iso.multiprocessing, "parent_process", lambda: object())
    monkeypatch.setattr(vector_store, "_store", object())
    monkeypatch.setattr(store, "_chunks", [A])
    monkeypatch.setattr(bm25_store, "_chunks", [A])

    def workspace(*, prefix, dir):
        assert dir == RUNS
        path = dir / (prefix + str(len(state.paths)))
        state.paths.append(path)
        return str(path)

    def read():
        work = state.paths[-1]
        assert store._DATA_DIR == ingest_pdf._DATA_DIR == SOURCE
        assert vector_store._PERSIST_DIR == work / "chroma_db"
        assert store._CACHE_FILE == work / "previews" / "chunks_cache.json"
        assert pdf_preview._PREVIEW_DIR == work / "previews"
        assert vlm_caption._CACHE_DIR == work / "previews" / "captions"
        assert ocr._CACHE_DIR == work / "previews" / "ocr"
        assert table_calc._DATA_DIRS == (SOURCE, SOURCE / "uploads")
        assert os.environ["FINRAG_REBUILD_INDEX"] == "0"
        assert vector_store._store is None
        return [A, B]

    def answer(question, doc_id):
        state.selected.append(doc_id)
        if doc_id == B["doc_id"] and state.fail:
            raise state.fail
        return {"answer": "72 [x p.1]", "hits": [{"id": "x", "doc_id": doc_id, "page": 1, "text": "72"}]}

    def index(rows, *, rebuild):
        assert not rebuild
        state.builds.append(os.environ["FINRAG_CHUNK_SIZE"])
        if state.fail:
            raise state.fail
        vector_store._store = object()

    monkeypatch.setattr(iso.tempfile, "mkdtemp", workspace)
    monkeypatch.setattr(iso, "ProcessPoolExecutor", _executor(state, read, index, answer))
    monkeypatch.setenv("FINRAG_REBUILD_INDEX", "1")
    return state


def _executor(state, read, index, answer):
    class Pool:
        def __init__(self, *, max_workers, mp_context):
            assert max_workers == 1
            assert mp_context.get_start_method() == "spawn"

        def __enter__(self):
            return self

        def __exit__(self, *args):
            if state.exit_error and len(state.paths) == 3:
                raise OSError("teardown")

        def submit(self, fn, *args):
            result = Future()
            with pytest.MonkeyPatch.context() as mp:
                for mod, names in (
                    (store, "_DATA_DIR _CACHE_FILE"), (ingest_pdf, "_DATA_DIR"),
                    (vector_store, "_PERSIST_DIR"), (table_calc, "_DATA_DIRS"),
                    (pdf_preview, "_PREVIEW_DIR"), (ocr, "_CACHE_DIR"),
                    (vlm_caption, "_CACHE_DIR"), (iso, "_active"),
                ):
                    for name in names.split():
                        mp.setattr(mod, name, getattr(mod, name))
                mp.setattr(os, "environ", dict(os.environ))
                mp.setattr(vector_store, "_store", None)
                mp.setattr(store, "_chunks", None)
                mp.setattr(bm25_store, "_chunks", None)
                mp.setattr(store, "load_chunks", read)
                mp.setattr(vector_store, "ensure_indexed", index)
                mp.setattr(bm25_store, "ensure_bm25", Mock())
                mp.setattr("pipeline.run_once", answer)
                result.set_result(fn(*args))
            return result
    return Pool


@pytest.mark.parametrize("interrupt", [False, True])
def test_office_read_only_existing_and_new_no_implicit_delete(sandbox, shared, interrupt):
    if interrupt:
        sandbox.fail = KeyboardInterrupt
        with pytest.raises(KeyboardInterrupt):
            office.main()
    else:
        assert office.main() == 0
    assert sandbox.selected == [A["doc_id"], B["doc_id"]]
    assert len(sandbox.paths) == 1
    assert shared.mock_calls == []
    assert store._chunks == [A]


@pytest.mark.parametrize("failure", [None, "teardown", "build"])
def test_private_chunk_runs_no_repair_or_cross_run_handles(sandbox, shared, monkeypatch, failure):
    monkeypatch.setattr(sys, "argv", ["eval", "--corpus", str(SOURCE)])
    handle = vector_store._store
    sandbox.exit_error = failure == "teardown"
    if failure == "build":
        sandbox.fail = TimeoutError("build")
    if failure:
        with pytest.raises(OSError, match=failure):
            chunk.main()
        assert not sandbox.outputs
    else:
        chunk.main()
        assert len(sandbox.outputs) == 1
    assert sandbox.builds == (["600"] if failure == "build" else ["600", "600", "400"])
    assert len(set(sandbox.paths)) == len(sandbox.builds)
    assert vector_store._store is handle
    assert store._chunks == bm25_store._chunks == [A]
    assert os.environ["FINRAG_REBUILD_INDEX"] == "1"
    assert shared.mock_calls == []


def test_reject_warm_interpreter_before_build(sandbox, shared):
    with pytest.raises(RuntimeError, match="已有索引"):
        iso._run(SOURCE, object(), ())
    assert shared.mock_calls == []
    assert not sandbox.paths


@pytest.mark.parametrize("module", [chunk, office])
def test_question_source_inside_shared_storage_is_rejected_before_read(shared, monkeypatch, module):
    monkeypatch.setattr(iso, "_ROOT", SOURCE.parent)
    unsafe = iso._ROOT / "data" / "previews" / "cases.json"
    reject = Mock(side_effect=AssertionError("read"))
    monkeypatch.setattr(Path, "read_bytes", reject)
    monkeypatch.setattr(Path, "read_text", reject)
    if module is chunk:
        monkeypatch.setattr(sys, "argv", ["eval", "--dataset", str(unsafe)])
    else:
        monkeypatch.setattr(office, "QUESTIONS", unsafe)
    with pytest.raises(ValueError, match="评测"):
        module.main()
    reject.assert_not_called()
    assert not shared.mock_calls


def test_link_in_private_input_rejected_before_creating_storage(shared, sandbox, monkeypatch):
    monkeypatch.setattr(Path, "is_symlink", lambda p: p == SOURCE / A["doc_id"])
    with pytest.raises(ValueError, match="链接"):
        office.main()
    assert not sandbox.paths
    assert shared.mock_calls == []
