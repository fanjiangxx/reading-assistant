"""原件、历史备份与索引操作全用内存记录器。"""

from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

import reindex
import reingest_epub
import vector_store

DOC = Path("synthetic") / "trial.epub"
OTHER = {"doc_id": "second.md", "id": "second", "text": "旧文", "page": 1}
CHUNK = {"doc_id": DOC.name, "id": "first", "text": "新文", "page": 1}


class Index:
    doc_id = DOC.name

    def __init__(self):
        self.rows = {c["id"]: c for c in (CHUNK, OTHER)}
        self.reset_collection = Mock(side_effect=AssertionError("全库重置"))
        self.delete_log = []

    def get(self, where, include):
        assert where == {"doc_id": self.doc_id}
        rows = [c for c in self.rows.values() if c["doc_id"] == self.doc_id]
        return {"ids": [c["id"] for c in rows], "documents": [c["text"] for c in rows],
                "metadatas": [{k: v for k, v in c.items() if k != "text"} for c in rows]}

    def delete(self, ids):
        self.delete_log.extend(ids)
        for key in ids:
            self.rows.pop(key, None)

    def add_documents(self, documents, ids):
        for idx, doc in zip(ids, documents, strict=True):
            self.rows[idx] = dict(doc.metadata, text=doc.page_content)


@pytest.fixture
def state(monkeypatch):
    st = SimpleNamespace(deleted=[], replaced=[], backup=False, wipe=Mock(), index=Index(),
                         bm=Mock(), parse=Mock(return_value=[CHUNK]))
    st.generation = 1
    original_stat = Path.stat

    def stat_of(path, *a, **kw):
        if path == DOC:
            return SimpleNamespace(st_dev=1, st_ino=st.generation, st_size=10, st_mtime_ns=1)
        return original_stat(path, *a, **kw)

    monkeypatch.setattr(Path, "stat", stat_of)
    monkeypatch.setattr(Path, "unlink", lambda p, **kw: st.deleted.append(p))
    monkeypatch.setattr(Path, "is_file", lambda p: p == DOC)
    monkeypatch.setattr(Path, "exists", lambda p: p == DOC or (p.suffix == ".bak" and st.backup))
    monkeypatch.setattr("os.replace", lambda *a: st.replaced.append(a))
    monkeypatch.setattr(Path, "rglob", lambda *_: [DOC])
    monkeypatch.setattr("ingest_pdf.list_data_files", lambda *_: [DOC])
    monkeypatch.setattr(reindex, "_resolve_library_file", lambda _: DOC)
    monkeypatch.setattr(reindex, "wipe_persist_dir", st.wipe, raising=False)
    monkeypatch.setattr(reindex, "ingest_path", st.parse)
    monkeypatch.setattr(reindex, "load_chunks", lambda: [CHUNK, OTHER])
    monkeypatch.setattr(reindex, "drop_doc_from_cache", lambda _: [])
    monkeypatch.setattr(reindex, "clear_chunks", Mock())
    monkeypatch.setattr(reindex, "ensure_bm25", st.bm)
    monkeypatch.setattr(reindex, "reset_bm25", Mock())
    monkeypatch.setattr(vector_store, "_get_store", lambda: st.index)
    return st


@pytest.mark.parametrize("backup", [False, True])
def test_reingest_failure_and_retry_never_take_cleanup_rights(state, backup):
    state.backup = backup
    state.parse.side_effect = ValueError("invalid")
    with pytest.raises(ValueError, match="invalid"):
        reingest_epub.main()
    assert (state.deleted, state.replaced) == ([], [])
    state.parse.side_effect = None
    assert reingest_epub.main() == 0
    assert (state.deleted, state.replaced) == ([], [])
    assert state.index.rows["second"] == OTHER
    state.wipe.assert_not_called()


@pytest.mark.parametrize("error", [TimeoutError, RuntimeError, KeyboardInterrupt])
def test_delete_failure_preserves_source_and_other_collections(state, monkeypatch, error):
    original = state.index.delete
    monkeypatch.setattr(state.index, "delete", Mock(side_effect=error))
    try:
        with pytest.raises(error):
            reindex.remove_document(DOC.name)
    finally:
        assert (state.deleted, state.wipe.call_count) == ([], 0)
        assert state.index.rows == {"first": CHUNK, "second": OTHER}
        state.index.reset_collection.assert_not_called()
    monkeypatch.setattr(state.index, "delete", original)
    result = reindex.remove_document(DOC.name)
    assert result["mode"] == "remove"
    assert result["deleted_chunks"] == 1
    assert result["removed_file"]
    assert state.deleted == [DOC]
    assert state.index.rows == {"second": OTHER}
    assert state.index.delete_log == ["first"]


def test_cache_failure_does_not_commit_file_removal(state):
    state.bm.side_effect = RuntimeError("sparse")
    with pytest.raises(RuntimeError, match="sparse"):
        reindex.remove_document(DOC.name)
    assert state.deleted == []
    assert state.index.rows["second"] == OTHER


def test_ambiguous_library_identity_never_selects_first(monkeypatch):
    root = DOC.parent.absolute()
    monkeypatch.setattr(reindex, "_DATA_DIR", root)
    monkeypatch.setattr(reindex, "list_data_files", lambda _: [root / DOC.name, root / "sub" / DOC.name])
    with pytest.raises(ValueError, match="同名"):
        reindex._resolve_library_file(DOC.name)


def test_upload_cannot_claim_another_document_id(state):
    state.parse.return_value = [OTHER]
    with pytest.raises(ValueError, match="解析"):
        reindex.upsert_document(DOC)
    assert state.index.delete_log == []
    assert state.deleted == []


def test_epub_maintenance_skips_inflight_and_unrelated_files(state, monkeypatch):
    pending = Path("synthetic") / "previews" / "incoming" / "trial.epub"
    monkeypatch.setattr(Path, "rglob", lambda *_: [DOC, pending])
    monkeypatch.setattr("ingest_pdf.list_data_files", lambda *_: [DOC, Path("other.md")])
    assert reingest_epub.main() == 0
    state.parse.assert_called_once_with(DOC)


def test_last_damaged_file_can_still_be_explicitly_removed(state, monkeypatch):
    monkeypatch.setattr(reindex, "drop_doc_from_cache", lambda _: None)
    monkeypatch.setattr(reindex, "list_data_files", lambda *_: [DOC])
    monkeypatch.setattr(reindex, "load_chunks", Mock(side_effect=FileNotFoundError))
    assert reindex.remove_document(DOC.name)["removed_file"]
    assert state.deleted == [DOC]


def test_missing_document_only_removes_its_own_orphan_vectors(state, monkeypatch):
    monkeypatch.setattr(reindex, "_resolve_library_file", lambda _: None)
    assert reindex.remove_document(DOC.name)["removed_file"] is False
    assert state.index.rows == {"second": OTHER}
    with pytest.raises(FileNotFoundError):
        reindex.remove_document(DOC.name)
    assert not state.deleted


def test_legacy_upload_cannot_consume_temporary_file(state, monkeypatch):
    import worker

    monkeypatch.setattr(worker, "_DATA_ROOT", DOC.parent.absolute())
    pending = worker._DATA_ROOT / "previews" / "incoming" / DOC.name
    monkeypatch.setattr(Path, "is_file", lambda p: p == pending)
    monkeypatch.setattr(worker.job_queue, "set_job", Mock())
    monkeypatch.setattr(worker.job_queue, "ack", Mock())
    monkeypatch.setattr(worker, "upsert_document", Mock(side_effect=ValueError))
    worker.process(dict(job_id="legacy", path=str(pending), _raw="old"))
    worker.upsert_document.assert_not_called()


def test_delete_not_confirmed_keeps_file(state, monkeypatch):
    monkeypatch.setattr(state.index, "delete", Mock())
    with pytest.raises(RuntimeError, match="未能确认"):
        reindex.remove_document(DOC.name)
    assert state.deleted == []
    assert state.index.rows["second"] == OTHER


def test_index_timeout_no_blind_second_write(state, monkeypatch):
    add = Mock(side_effect=TimeoutError)
    monkeypatch.setattr(state.index, "add_documents", add)
    with pytest.raises(TimeoutError):
        reindex.upsert_document(DOC)
    assert add.call_count == 1
    assert state.index.delete_log == []
    assert not state.deleted


def test_replaced_source_cannot_be_deleted_by_stale_request(state, monkeypatch):
    original = state.index.delete

    def replace_during_delete(ids):
        original(ids)
        state.generation += 1

    monkeypatch.setattr(state.index, "delete", replace_during_delete)
    with pytest.raises(RuntimeError, match="变更"):
        reindex.remove_document(DOC.name)
    assert state.deleted == []


@pytest.mark.parametrize("name", ["", ".", "..", "../book", "sub/book", "x:y", "sub\\book"])
def test_invalid_target_is_rejected_before_index(state, name):
    with pytest.raises(ValueError, match="书名"):
        reindex.remove_document(name)
    assert not state.index.delete_log
    assert state.deleted == []


def test_delete_route_never_clears_preview_or_record_after_index_timeout(state, monkeypatch):
    from routers import library

    preview = Mock()
    record = Mock()
    monkeypatch.setattr(library, "remove_preview", preview)
    monkeypatch.setattr(library.doc_store, "delete", record)
    delete = state.index.delete
    monkeypatch.setattr(state.index, "delete", Mock(side_effect=TimeoutError))
    assert library.library_delete(DOC.name).status_code == 500
    assert not state.deleted
    preview.assert_not_called()
    record.assert_not_called()
    monkeypatch.setattr(state.index, "delete", delete)
    assert library.library_delete_post(DOC.name).status_code == 200
    assert state.deleted == [DOC]
    preview.assert_called_once_with(DOC.name)
    record.assert_called_once_with(DOC.name)
