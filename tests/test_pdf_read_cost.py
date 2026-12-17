"""Synthetic PDF and caption store. No document, credential or network access."""

import io
import json
import stat
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from hashlib import sha256
from pathlib import Path
from threading import Event
from types import SimpleNamespace as NS

import openai
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from published_pdf_sample import published_pdf

import auth
import book_view
import ingest_pdf
import store
import vlm_caption as vlm
from routers import reader, security

BODY = "图一 不同时段的记录数量。横轴表示月份，纵轴表示记录数量。"
CAP = "图中春季记录数高于冬季。"
EMPTY = "本页没有可读图表"
PDF = Path("synthetic") / "trial.pdf"


def memory_files(mp, state):
    root = PDF.parent / "cache"
    original = Path.stat
    original_open = Path.open
    state.blob = b"X" * 111

    def stream(path, *args, **kw):
        if path == PDF:
            assert args == ("rb",)
            return io.BytesIO(state.blob)
        return original_open(path, *args, **kw)

    def info(p, *a, **kw):
        if p == PDF:
            size, stamp = 111, state.version
        elif root in p.parents:
            if p not in state.files:
                raise FileNotFoundError
            size, stamp = len(state.files[p]), state.writes
        else:
            return original(p, *a, **kw)
        return NS(st_mode=stat.S_IFREG, st_size=size, st_mtime_ns=stamp)

    def write(p, value, **kw):
        assert root in p.parents
        state.files[p] = value
        state.writes += 1

    def replace(p, dest):
        assert root in dest.parents
        state.files[dest] = state.files[p]

    read = Path.read_text
    def test_path(check):
        return lambda p, **kw: (p == PDF or p in state.files) if PDF.parent in p.parents else check(p, **kw)

    mp.setattr(Path, "exists", test_path(Path.exists))
    mp.setattr(Path, "is_file", test_path(Path.is_file))
    mp.setattr(Path, "stat", info)
    mp.setattr(Path, "open", stream)
    mp.setattr(Path, "mkdir", lambda p, **kw: None)
    mp.setattr(Path, "read_text", lambda p, **kw: state.files[p] if root in p.parents else read(p, **kw))
    mp.setattr(Path, "write_text", write)
    mp.setattr(Path, "replace", replace)
    mp.setattr(vlm, "_CACHE_DIR", root)
    mp.setattr(vlm, "_writer_lock", lambda *a: nullcontext(), raising=False)
    mp.setattr(store, "_read_disk", lambda _: None)
    mp.setattr(store, "_write_disk", lambda *_: None)
    mp.setattr(store, "_chunks", None)
    mp.setattr(store, "_sig", None)


@pytest.fixture
def pdf(monkeypatch):
    state = NS(files={}, version=1, calls=[], writes=0, reply=CAP, rendered=0)
    memory_files(monkeypatch, state)
    for module in (store, book_view):
        monkeypatch.setattr(module, "list_data_files", lambda *a: [PDF])
    page = NS(rect=NS(width=100, height=100), get_text=lambda: BODY,
              get_image_info=lambda: [{"bbox": (1, 1, 90, 90)}])

    class Document(list):
        def close(self):
            pass

    def render(*a, **kw):
        state.rendered += 1
        return b"synthetic-image"

    def create(**kwargs):
        state.calls.append(kwargs["model"])
        value = state.reply
        if callable(value):
            value = value()
        if isinstance(value, Exception):
            raise value
        choice = NS(message=NS(content=value), finish_reason="stop")
        return NS(choices=[choice], usage=NS(prompt_tokens=15, completion_tokens=3))

    def sdk(**kw):
        state.options = kw
        return NS(chat=NS(completions=NS(create=create)), close=lambda: None)

    monkeypatch.setattr(openai, "OpenAI", sdk)
    state.page_count = 1
    monkeypatch.setattr(vlm.pymupdf, "open", lambda *a, **kw: Document([page] * state.page_count))
    monkeypatch.setattr(vlm, "_render_png", render)
    monkeypatch.setenv("FINRAG_VLM_CAPTION", "1")
    monkeypatch.setenv("FINRAG_PDF_TABLES", "0")
    monkeypatch.setenv("FINRAG_VLM_MAX_PAGES", "20")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "synthetic")
    monkeypatch.setenv("DEEPSEEK_BASE_URL", "https://unit.invalid/v1")
    monkeypatch.setattr(auth, "user_from_request", lambda r: state.user)
    state.user = dict(id=7, username="A")
    state.page = page
    app = FastAPI()
    app.include_router(reader.router)
    app.add_exception_handler(security.AuthenticationRequired, security.unauthenticated_response)
    with TestClient(app) as state.client:
        yield state


def read_three(pdf, caption=""):
    expected = BODY + ("\n【图表说明】" + caption if caption else "")
    counts = []
    with published_pdf(pdf, PDF) as get:
        for action in ("text", "locate", "locate"):
            before = len(pdf.calls)
            res = get(action)
            assert res.status_code == 200
            counts.append(len(pdf.calls) - before)
            obj = res.json()
            if action == "text":
                body = obj["text"]
            else:
                assert body[obj["start"]:obj["end"]] == expected
        assert body == expected
    assert counts == [0, 0, 0]


@pytest.mark.parametrize(("reply", "enabled"), [(CAP, "1"), (EMPTY, "1"), (CAP, "0")])
def test_get_text_and_two_locations_do_not_authorize_captioning(pdf, monkeypatch, reply, enabled):
    pdf.reply = reply
    monkeypatch.setenv("FINRAG_VLM_CAPTION", enabled)
    counts = []
    with published_pdf(pdf, PDF) as get:
        for action in ("text", "locate", "locate"):
            before = len(pdf.calls)
            response = get(action)
            assert response.status_code == 200
            counts.append(len(pdf.calls) - before)
    assert counts == [0, 0, 0]
    assert pdf.rendered == pdf.writes == 0


def test_unauthenticated_read_stays_blocked(pdf):
    pdf.user = None
    for action in ("text", "locate"):
        assert pdf.client.get("/book/" + action, params={"doc_id": PDF.name}).status_code == 401
    assert not pdf.calls


def test_cold_library_and_worker_share_only_committed_text(pdf):
    assert store.load_chunks()[0]["text"] == BODY
    assert not pdf.calls
    built = ingest_pdf.ingest_path(PDF)
    assert CAP in built[0]["text"]
    assert store.load_chunks() == built
    read_three(pdf, CAP)
    store.clear_chunks()
    assert store.load_chunks() == built
    assert len(pdf.calls) == pdf.rendered == 1
    assert pdf.options["max_retries"] == 0
    pdf.version += 1
    read_three(pdf)
    assert store.load_chunks()[0]["text"] == BODY
    assert len(pdf.calls) == 1
    assert CAP in ingest_pdf.ingest_path(PDF)[0]["text"]
    assert len(pdf.calls) == 2


@pytest.mark.parametrize("reply", [CAP, EMPTY])
def test_approved_concurrent_ingestion_coalesces_and_policy_changes_invalidate(pdf, monkeypatch, reply):
    pdf.reply = reply
    with ThreadPoolExecutor(max_workers=4) as pool:
        batches = list(pool.map(ingest_pdf.ingest_path, [PDF] * 6))
    assert len(pdf.calls) == 1
    assert all(batch == batches[0] for batch in batches)
    read_three(pdf, CAP if reply == CAP else "")
    monkeypatch.setenv("FINRAG_VLM_MODEL", "other-vision")
    read_three(pdf)
    ingest_pdf.ingest_path(PDF)
    assert len(pdf.calls) == 2


def test_inflight_does_not_block_readers_or_publish_stale_result(pdf):
    entered, release = Event(), Event()

    def slow():
        entered.set()
        assert release.wait(4)
        return CAP

    pdf.reply = slow
    with ThreadPoolExecutor(max_workers=2) as pool:
        publishing = pool.submit(ingest_pdf.ingest_path, PDF)
        try:
            assert entered.wait(2)
            pool.submit(read_three, pdf).result(timeout=2)
            pdf.version += 1
        finally:
            release.set()
        assert CAP not in publishing.result()[0]["text"]
    read_three(pdf)
    assert len(pdf.calls) == 1


@pytest.mark.parametrize("bad", [RuntimeError("upstream-private"), "", " "])
def test_retry_requires_explicit_ingestion_after_cooldown(pdf, monkeypatch, caplog, bad):
    clock = NS(now=1000)
    monkeypatch.setattr(vlm, "time", lambda: clock.now, raising=False)
    pdf.reply = bad
    ingest_pdf.ingest_path(PDF)
    assert "upstream-private" not in caplog.text
    pdf.reply = CAP
    assert ingest_pdf.ingest_path(PDF)[0]["text"] == BODY
    assert len(pdf.calls) == 1
    clock.now += 3600
    store.clear_chunks()
    read_three(pdf)
    assert store.load_chunks()[0]["text"] == BODY
    assert len(pdf.calls) == 1
    assert CAP in ingest_pdf.ingest_path(PDF)[0]["text"]
    assert len(pdf.calls) == 2


def test_explicit_empty_result_counts_towards_the_page_budget(pdf, monkeypatch):
    pdf.reply = EMPTY
    monkeypatch.setenv("FINRAG_VLM_MAX_PAGES", "1")
    for index in (1, 2, 1):
        assert not vlm.page_caption(PDF, index, page_obj=pdf.page)
    assert len(pdf.calls) == 1


def test_same_version_legacy_record_remains_readable(pdf):
    cache = vlm._CACHE_DIR / (PDF.name + ".json")
    source = dict(name_sha256=sha256(PDF.name.encode()).hexdigest(), sha256=sha256(pdf.blob).hexdigest())
    pdf.files[cache] = json.dumps(dict(sig=[111, 1], pages={"1": CAP}, source=source))
    read_three(pdf, CAP)
    assert CAP in store.load_chunks()[0]["text"]
    assert CAP in ingest_pdf.ingest_path(PDF)[0]["text"]
    pdf.version += 1
    read_three(pdf)
    assert not pdf.calls


def test_corrupt_cache_never_triggers_repair_during_read(pdf):
    pdf.files[vlm._CACHE_DIR / (PDF.name + ".json")] = "{"
    read_three(pdf)
    assert not pdf.calls


def test_library_count_and_history_never_enhance_even_after_reset(pdf, monkeypatch):
    from routers import library, sessions

    monkeypatch.setattr(library.cache, "get_json", lambda *_: None)
    monkeypatch.setattr(library.cache, "bump", lambda *_: None)
    monkeypatch.setattr(library.cache, "set_json", lambda *_: False)
    monkeypatch.setattr(library.doc_store, "rows", lambda: {})
    monkeypatch.setattr(library.doc_store, "record", lambda *_: None)
    monkeypatch.setattr(library, "list_data_files", lambda *_: [PDF])
    assert json.loads(library.library().body)["books"][0]["chunk_count"] == 1
    store.clear_chunks()
    message = {"role": "assistant", "content": f"参考 [{PDF.name}_001 p.1]"}
    result = sessions._backfill_message_hits([message], PDF.name)
    assert result[0]["hits"][0]["text"] == BODY
    assert not pdf.calls


def test_full_reindex_can_enhance_after_a_cold_read(pdf, monkeypatch):
    import reindex

    index = []
    monkeypatch.setattr(reindex, "ensure_indexed", lambda batch, *, rebuild: index.extend(batch))
    monkeypatch.setattr(reindex, "reset_bm25", lambda: None)
    monkeypatch.setattr(reindex, "ensure_bm25", lambda *a, **kw: None)
    assert store.load_chunks()[0]["text"] == BODY
    assert not pdf.calls
    assert reindex.rebuild_all()["chunks"] == 1
    assert index == store.load_chunks()
    assert CAP in index[0]["text"]
    read_three(pdf, CAP)
    assert len(pdf.calls) == 1
