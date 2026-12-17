"""上传与消费共用的内存文件、队列及索引。"""

import asyncio
import errno
import io
import json
import os
import stat
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock

import pytest
from test_index_ownership import Index
from upload_transport import Queue, isolate_receipts

import job_queue
import reindex
import vector_store
import worker
from routers import library

ROOT = Path("synthetic").absolute()
DEST = ROOT / "uploads" / "trial.md"
BACKUP = DEST.with_name(DEST.name + ".bak")


class Files(dict):
    def __init__(self, mp):
        super().__init__({DEST: b"old", BACKUP: b"unrelated"})
        self.deleted = []
        self.dirs = set()
        self.publish = []
        self.stamps = {}
        original = Path.stat

        def info(p, *a, **kw):
            if ROOT not in p.parents:
                return original(p, *a, **kw)
            if p not in self and p not in self.dirs:
                # POSIX pathlib checks errno when probing for a missing symlink.
                raise FileNotFoundError(errno.ENOENT, os.strerror(errno.ENOENT), p)
            return NS(st_size=len(self.get(p, b"")), st_mtime_ns=self.stamps.get(p, 1),
                      st_dev=1, st_ino=self.stamps.get(p, 1),
                      st_mode=stat.S_IFDIR if p in self.dirs else stat.S_IFREG)

        mp.setattr(Path, "stat", info)
        mp.setattr(Path, "mkdir", lambda p, **kw: self.mkdir(p, **kw))
        mp.setattr(Path, "is_file", lambda p: p in self)
        mp.setattr(Path, "exists", lambda p: p in self or p in self.dirs)
        mp.setattr(Path, "rmdir", lambda p: self.dirs.discard(p))
        mp.setattr(Path, "replace", lambda p, q: self.replace(p, q))
        mp.setattr(os, "replace", self.replace)
        mp.setattr(Path, "unlink", lambda p, **kw: self.unlink(p))
        mp.setattr(Path, "open", lambda p, *a, **kw: self.open(p, *a, **kw))

    def mkdir(self, path, **kw):
        assert ROOT in path.parents
        if path in self.dirs and not kw.get("exist_ok"):
            raise FileExistsError
        self.dirs.add(path)

    def replace(self, p, q):
        assert ROOT in q.parents
        assert ROOT in p.parents
        self.publish.append((p, q))
        self[q] = self.pop(p)
        self.stamps[q] = self.stamps.pop(p, 1)

    def unlink(self, p):
        self.deleted.append(p)
        self.pop(p, None)

    def open(self, p, mode="r", **kw):
        assert ROOT in p.parents
        if mode == "rb":
            if p not in self:
                raise FileNotFoundError
            return io.BytesIO(self[p])
        assert mode in ("wb", "xb")
        if mode == "xb" and p in self:
            raise FileExistsError
        files = self

        class Writer(io.BytesIO):
            def close(self):
                if not self.closed:
                    files[p] = self.getvalue()
                    files.stamps[p] = len(files.stamps) + 2
                super().close()

        return Writer()


def upload(data):
    file = NS(filename=DEST.name, read=AsyncMock(return_value=data))
    return asyncio.run(library.upload_book(file))


@pytest.fixture
def case(monkeypatch):
    files = Files(monkeypatch)
    isolate_receipts(files, monkeypatch, ROOT)
    monkeypatch.setenv("FINRAG_REDIS", "auto")
    queue = Queue()
    queue.register_old("legacy", DEST.name)
    queue.register_old("prior", "legacy.md")
    index = Index()
    index.rows = {}
    monkeypatch.setattr(library, "_UPLOAD_DIR", DEST.parent)
    monkeypatch.setattr(worker, "_DATA_ROOT", ROOT)
    monkeypatch.setattr(reindex, "_DATA_DIR", ROOT)
    monkeypatch.setattr(reindex, "list_data_files", lambda *_a: [DEST] if DEST in files else [])
    monkeypatch.setattr(job_queue.cache, "client", lambda: queue)
    monkeypatch.setattr(library.doc_store, "record", Mock())
    monkeypatch.setattr(reindex, "clear_chunks", Mock())
    monkeypatch.setattr(reindex, "reset_bm25", Mock())
    monkeypatch.setattr(reindex, "ensure_bm25", Mock())
    monkeypatch.setattr(reindex, "load_chunks", lambda: list(index.rows.values()))
    monkeypatch.setattr(vector_store, "_get_store", lambda: index)
    index.doc_id = DEST.name
    seen = []

    def parse(path, doc_id=None, **kw):
        data = files[path]
        seen.append(data)
        if data == b"broken":
            raise ValueError("invalid")
        return [dict(doc_id=doc_id or path.name, id="x", text=data.decode(), page=1)]

    monkeypatch.setattr(reindex, "ingest_path", parse)
    return NS(files=files, queue=queue, index=index, seen=seen)


def test_reverse_order_duplicate_and_original_not_replaced_until_ready(case):
    assert upload(b"one").status_code == upload(b"two").status_code == 202
    a, b = case.queue.items
    assert case.files[DEST] == b"old"
    assert case.files[BACKUP] == b"unrelated"
    worker.process(b)
    worker.process(a)
    worker.process(b)
    assert case.files[DEST] == b"two"
    assert case.files[BACKUP] == b"unrelated"
    assert case.seen == [b"two"]
    assert job_queue.get_job(b["job_id"])["status"] == "ready"
    assert job_queue.get_job(a["job_id"])["status"] == "failed"
    assert len(case.files.publish) == 1


@pytest.mark.parametrize("existing", [True, False])
def test_failed_upload_and_retry_only_dispose_own_stage(case, existing):
    if not existing:
        case.files.pop(DEST)
    before = dict(case.files)
    assert upload(b"broken").status_code == 202
    failed = case.queue.items[0]
    worker.process(failed)
    assert job_queue.get_job(failed["job_id"])["status"] == "failed"
    assert case.files == before
    assert upload(b"valid").status_code == 202
    worker.process(case.queue.items[-1])
    assert case.files == {BACKUP: b"unrelated", DEST: b"valid"}
    assert not {DEST, BACKUP}.intersection(case.files.deleted)


def test_missing_enqueue_reply_no_fallback_or_cleanup(case):
    case.queue.lost = True
    result = upload(b"accepted")
    assert result.status_code == 503
    item, = case.queue.items
    assert json.loads(result.body)["job_id"] == item["job_id"]
    assert case.files[DEST] == b"old"
    assert not case.files.deleted
    assert not case.seen
    worker.process(item)
    assert case.files[DEST] == b"accepted"
    assert case.seen == [b"accepted"]


def test_known_offline_sync_fallback_keeps_previous_on_index_error(case, monkeypatch):
    monkeypatch.setattr(job_queue.cache, "client", lambda: None)
    monkeypatch.setattr(case.index, "add_documents", Mock(side_effect=TimeoutError))
    assert upload(b"valid").status_code == 500
    assert case.files == {BACKUP: b"unrelated", DEST: b"old"}
    assert not case.files.publish


def test_legacy_task_does_not_take_backup_on_parse_failure(case):
    case.files[DEST] = b"broken"
    worker.process(dict(job_id="legacy", path=str(DEST), doc_id=DEST.name, _raw="legacy"))
    assert job_queue.get_job("legacy")["status"] == "failed"
    assert case.files == {BACKUP: b"unrelated", DEST: b"broken"}
    assert not case.files.deleted
    assert not case.files.publish


def test_modified_stage_not_parsed_or_disposed(case):
    assert upload(b"first").status_code == 202
    stage, = set(case.files) - {DEST, BACKUP}
    case.files[stage] = b"other"
    worker.process(case.queue.items[0])
    assert not case.seen
    assert case.files[stage] == b"other"
    assert case.files[DEST] == b"old"


def test_newer_document_arrives_during_indexing(case, monkeypatch):
    original = case.index.add_documents

    def changed(**kwargs):
        original(**kwargs)
        case.files[DEST] = b"external"

    monkeypatch.setattr(case.index, "add_documents", changed)
    assert upload(b"planned").status_code == 202
    task, = case.queue.items
    worker.process(task)
    assert job_queue.get_job(task["job_id"])["status"] == "failed"
    assert case.files == {DEST: b"external", BACKUP: b"unrelated"}
    assert not case.index.rows
    assert not case.files.publish


def test_publish_error_restores_exact_index_for_previous_document(case, monkeypatch):
    previous = dict(id="x", doc_id=DEST.name, text="old", page=1)
    case.index.rows["x"] = previous
    monkeypatch.setattr(case.files, "replace", Mock(side_effect=PermissionError))
    assert upload(b"candidate").status_code == 202
    task, = case.queue.items
    worker.process(task)
    assert job_queue.get_job(task["job_id"])["status"] == "failed"
    assert case.index.rows == {"x": previous}
    assert case.files == {DEST: b"old", BACKUP: b"unrelated"}


def test_unknown_push_result_preserves_candidate(case, monkeypatch):
    monkeypatch.setattr(case.queue, "lpush", Mock(return_value=None))
    assert upload(b"candidate").status_code == 503
    assert case.files[DEST] == b"old"
    assert b"candidate" in case.files.values()
    assert not case.files.deleted
    assert not case.seen


def test_restore_only_authorized_version_and_reject_forged_target(case):
    assert upload(b"new").status_code == 202
    task, = case.queue.items
    before = dict(case.files)
    worker.process(dict(task, doc_id="another.md"))
    assert case.files == before
    assert not case.files.deleted
    assert not case.seen


def test_sync_upload_succeeds_once_on_known_queue_unavailability(case, monkeypatch):
    monkeypatch.setattr(job_queue.cache, "client", lambda: None)
    result = upload(b"new")
    assert result.status_code == 200
    assert json.loads(result.body)["mode"] == "sync-fallback"
    assert case.seen == [b"new"]
    assert case.files == {DEST: b"new", BACKUP: b"unrelated"}


def test_same_name_in_another_library_directory_is_not_replaced(case, monkeypatch):
    other = ROOT / DEST.name
    case.files[other] = b"different"
    monkeypatch.setattr(reindex, "list_data_files", lambda *_: [other, DEST])
    monkeypatch.setattr(job_queue.cache, "client", lambda: None)
    assert upload(b"ambiguous").status_code == 500
    assert case.files == {other: b"different", DEST: b"old", BACKUP: b"unrelated"}
    assert not case.seen


def test_unconfirmed_vector_write_cannot_publish_over_existing_book(case, monkeypatch):
    original = dict(id="x", doc_id=DEST.name, text="old", page=1)
    case.index.rows["x"] = original
    monkeypatch.setattr(case.index, "add_documents", Mock())
    monkeypatch.setattr(job_queue.cache, "client", lambda: None)
    assert upload(b"candidate").status_code == 500
    assert case.index.rows == {"x": original}
    assert case.files[DEST] == b"old"
    assert not case.files.publish


def test_cancelled_indexing_removes_only_proven_stage(case, monkeypatch):
    assert upload(b"candidate").status_code == 202
    monkeypatch.setattr(case.index, "add_documents", Mock(side_effect=KeyboardInterrupt))
    with pytest.raises(KeyboardInterrupt):
        worker.process(case.queue.items[0])
    assert case.files == {DEST: b"old", BACKUP: b"unrelated"}
    assert len(case.files.deleted) == 1
    assert not case.files.publish


def test_legacy_registered_data_root_job_remains_index_only(case):
    source = ROOT / "legacy.md"
    case.files[source] = b"legacy"
    case.index.doc_id = source.name
    before = dict(case.files)
    worker.process(dict(job_id="prior", path=str(source), doc_id=source.name, _raw="prior"))
    assert job_queue.get_job("prior")["status"] == "ready"
    assert case.seen == [b"legacy"]
    assert case.files == before
    assert not case.files.deleted
