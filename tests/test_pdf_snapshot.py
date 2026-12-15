"""Real PyMuPDF pages, synthetic files, fake caption and local OCR transports."""

import hashlib
import io
import json
import stat
from contextlib import contextmanager
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace as NS

import pymupdf as pm
import pytest

import ocr
import pdf_input
from tests import test_pdf_read_cost as base

vlm = base.vlm
PDF = base.PDF
OPEN = pm.open
RENDER = vlm._render_png


def produce(tag, shade, *, count=1, scanned=False):
    with OPEN() as doc:
        for _ in range(count):
            page = doc.new_page(width=300, height=300)
            if not scanned:
                page.insert_textbox(pm.Rect(20, 20, 270, 115), (tag + " chart. ") * 12, fontsize=10)
            pix = pm.Pixmap(pm.csRGB, pm.IRect(0, 0, 30, 30), 0)
            pix.clear_with(shade)
            page.insert_image(pm.Rect(25, 120, 190, 285), pixmap=pix)
        return doc.tobytes(no_new_id=True, deflate=False)


def images(blobs, *, scanned=False):
    result = {}
    for tag, data in blobs.items():
        with OPEN(stream=data, filetype="pdf") as doc:
            page = doc[0]
            image = page.get_pixmap(dpi=200).tobytes("png") if scanned else RENDER(page)
            result[sha256(image).digest()] = tag
    assert len(result) == len(blobs)
    return result


@pytest.fixture
def case(monkeypatch):
    gen = base.pdf.__wrapped__(monkeypatch)
    env = next(gen)
    env.reads = 0
    env.sent = []
    env.ocr = []
    env.swap = None
    env.during = None
    env.blob = produce("OLD", 18)
    old_stat, old_open = Path.stat, Path.open

    def info(path, *args, **kwargs):
        if path == PDF:
            return NS(st_mode=stat.S_IFREG, st_size=len(env.blob), st_mtime_ns=1)
        return old_stat(path, *args, **kwargs)

    def source(path, *args, **kwargs):
        if path != PDF:
            return old_open(path, *args, **kwargs)
        env.reads += 1
        return io.BytesIO(env.blob)

    def start(path=None, *args, **kwargs):
        doc = OPEN(stream=env.blob, filetype="pdf") if path == PDF else OPEN(path, *args, **kwargs)
        if env.swap is not None:
            env.blob, env.swap = env.swap, None
        return doc

    def describe(png):
        tag = env.images[sha256(png).digest()]
        env.sent.append(tag)
        if env.during is not None:
            env.blob, env.during = env.during, None
        return "MARK_" + tag

    def scan(png):
        tag = env.images[sha256(png).digest()]
        env.ocr.append(tag)
        return "SCAN_" + tag

    monkeypatch.setattr(Path, "stat", info)
    monkeypatch.setattr(Path, "open", source)
    monkeypatch.setattr(pm, "open", start)
    monkeypatch.setattr(vlm, "_render_png", RENDER)
    monkeypatch.setattr(vlm, "_ask_vlm", describe)
    monkeypatch.setattr(ocr, "_CACHE_DIR", vlm._CACHE_DIR / "ocr")
    monkeypatch.setattr(ocr, "ocr_available", lambda: True)
    monkeypatch.setenv("FINRAG_OCR", "1")
    monkeypatch.setattr(ocr, "_run_tesseract", scan)
    yield env
    gen.close()


def read(case, action):
    if action == "chunks":
        base.store.clear_chunks()
        return base.store.load_chunks()[0]["text"]
    if action == "ingest":
        return base.ingest_pdf.ingest_path(PDF)[0]["text"]
    response = case.client.get("/book/" + action, params=dict(doc_id=PDF.name, chunk_id=PDF.name + "_001"))
    assert response.status_code == 200
    data = response.json()
    if action == "locate":
        assert data["start"] == 0
        assert data["end"] == len(data["preview"])
        return data["preview"]
    return data["text"]


def check(case, tag, marker):
    body = read(case, "text")
    assert tag + " chart." in body
    assert ("MARK_" in body) is marker
    if marker:
        assert "MARK_" + tag in body
    assert read(case, "locate") == read(case, "chunks") == body


@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("where", ["stable", "before_open", "after_open", "inflight", "after_complete"])
def test_chart_bytes_belong_to_the_open_pdf(case, reverse, where):
    pair = dict(OLD=produce("OLD", 18), NEW=produce("NEW", 220))
    first, second = ("NEW", "OLD") if reverse else ("OLD", "NEW")
    assert len(pair[first]) == len(pair[second])
    case.images = images(pair)
    actual = second if where == "before_open" else first
    case.blob = pair[actual]
    if where == "after_open":
        case.swap = pair[second]
    if where == "inflight":
        case.during = pair[second]
    original = read(case, "ingest")
    assert case.sent == [actual]
    assert actual + " chart." in original
    if where == "after_complete":
        case.blob = pair[second]
    current = first if where == "stable" else second
    assert case.blob == pair[current]
    check(case, current, current == actual)
    record = json.loads(case.files[vlm._cache_file(PDF.name)])
    assert record["source"]["sha256"] == sha256(pair[actual]).hexdigest()
    assert record["attempts"] == 1
    assert case.sent == [actual]


@pytest.mark.parametrize("action", ["text", "locate", "chunks"])
def test_read_while_path_replaced_cannot_take_new_caption(case, action):
    pair = dict(OLD=produce("OLD", 18), NEW=produce("NEW", 220))
    case.images = images(pair)
    case.blob = pair["NEW"]
    read(case, "ingest")
    case.blob, case.swap = pair["OLD"], pair["NEW"]
    body = read(case, action)
    assert "OLD chart." in body
    assert "MARK_NEW" not in body
    assert case.sent == ["NEW"]


@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("action", ["text", "locate", "chunks", "ingest"])
def test_scan_and_ocr_are_bound_to_open_content(case, action, reverse):
    pair = dict(OLD=produce("OLD", 18, scanned=True), NEW=produce("NEW", 220, scanned=True))
    assert len(pair["OLD"]) == len(pair["NEW"])
    case.images = images(pair, scanned=True)
    first, second = ("NEW", "OLD") if reverse else ("OLD", "NEW")
    case.blob, case.swap = pair[first], pair[second]
    assert read(case, action) == "SCAN_" + first
    assert read(case, "text") == "SCAN_" + second
    assert read(case, "locate") == read(case, "chunks") == "SCAN_" + second
    assert case.ocr == [first, second]
    assert not case.sent


def test_scan_legacy_without_proof_is_not_reused(case):
    case.blob = produce("OLD", 18, scanned=True)
    case.images = images({"OLD": case.blob}, scanned=True)
    path = ocr._cache_file(PDF.name)
    case.files[path] = old = json.dumps(dict(sig=[len(case.blob), 1], pages={"1": "UNVERIFIED"}))
    assert read(case, "text") == read(case, "locate") == "SCAN_OLD"
    assert case.files[path] == old
    assert case.ocr == ["OLD"]
    assert not case.sent


@pytest.mark.parametrize("count", [1, 4, 8])
def test_constant_pdf_passes_regardless_of_page_count(case, count, monkeypatch):
    hashes = []

    def digest(data):
        if data == case.blob:
            hashes.append("snapshot")
        return sha256(data)

    def streamed(stream, name):
        hashes.append("stream")
        return hashlib.file_digest(stream, name)

    for module in (vlm, pdf_input):
        monkeypatch.setattr(module, "sha256", digest)
        monkeypatch.setattr(module, "file_digest", streamed)
    case.blob = produce("OLD", 18, count=count)
    case.images = images({"OLD": case.blob})
    read(case, "ingest")
    assert case.reads == 2
    assert hashes == ["snapshot", "stream"]
    assert len(case.sent) == count
    for action in ("text", "locate", "chunks", "ingest") * 2:
        case.reads = 0
        hashes.clear()
        assert "MARK_OLD" in read(case, action)
        assert case.reads == len(hashes) == (2 if action == "chunks" else 1)
        assert hashes[-1] == "snapshot"
    assert len(case.sent) == count


@pytest.mark.parametrize(("action", "exc"), [
    ("text", FileNotFoundError), ("locate", FileNotFoundError), ("locate", KeyError),
])
def test_reader_404_is_traceable_and_safe(case, monkeypatch, action, exc, caplog):
    def missing(*args, **kw):
        raise exc("private-path-marker")

    monkeypatch.setattr(pm, "open", missing)
    response = case.client.get("/book/" + action, params=dict(doc_id=PDF.name, chunk_id=PDF.name + "_001"))
    assert response.status_code == 404
    assert response.json()["ok"] is False
    assert "private-path-marker" not in response.text + caplog.text
    assert PDF.name not in response.text
    ref = response.headers["X-Error-Id"]
    assert len(ref) == 32
    assert any(ref in rec.message and action in rec.message and not rec.exc_info for rec in caplog.records)
    assert not case.sent


def test_unbound_page_cannot_supply_another_versions_image(case):
    pair = dict(OLD=case.blob, NEW=produce("NEW", 220))
    case.images = images(pair)
    case.blob = pair["NEW"]
    with OPEN(stream=pair["OLD"], filetype="pdf") as doc:
        assert vlm.page_caption(PDF, 1, page_obj=doc[0]) == "MARK_NEW"
    check(case, "NEW", True)
    assert case.sent == ["NEW"]


def test_scan_replacement_invalidates_warm_chunks(case):
    pair = dict(OLD=produce("OLD", 18, scanned=True), NEW=produce("NEW", 220, scanned=True))
    case.images = images(pair, scanned=True)
    for tag, data in pair.items():
        case.blob = data
        for _ in range(3):
            assert base.store.load_chunks()[0]["text"] == "SCAN_" + tag
    assert case.ocr == ["OLD", "NEW"]
    assert not case.sent


def test_publisher_waiting_for_lock_cannot_reset_a_newer_reservation(case, monkeypatch):
    old_stat = Path.stat
    original = dict(sig=[len(case.blob), 2], source=vlm._source(PDF), policy=vlm._policy(),
                    pages={"1": "new-valid"}, attempts=1)
    path = vlm._cache_file(PDF.name)
    case.images = images({"OLD": case.blob})

    @contextmanager
    def newer_writer(_):
        def newer_stat(p, *args, **kwargs):
            st = old_stat(p, *args, **kwargs)
            if p == PDF:
                st.st_mtime_ns = 2
            return st

        monkeypatch.setattr(Path, "stat", newer_stat)
        case.files[path] = json.dumps(original)
        yield

    monkeypatch.setattr(vlm, "_writer_lock", newer_writer)
    assert "MARK_" not in read(case, "ingest")
    assert not case.sent
    assert json.loads(case.files[path]) == original


@pytest.mark.parametrize("difference", [-1, 1])
def test_input_changed_during_capture_fails_before_render(case, monkeypatch, difference):
    old_open = Path.open

    def replaced(p, *args, **kwargs):
        if p == PDF:
            return io.BytesIO(case.blob[:-1] if difference == -1 else case.blob + b"x")
        return old_open(p, *args, **kwargs)

    monkeypatch.setattr(Path, "open", replaced)
    with pytest.raises(OSError, match="资料正在更新"):
        read(case, "ingest")
    assert not case.sent
    assert not case.files


def test_large_legacy_pdf_does_not_get_an_unbounded_snapshot_or_derived_content(case, monkeypatch):
    case.images = images({"OLD": case.blob})
    monkeypatch.setattr(pdf_input, "SNAPSHOT_LIMIT", len(case.blob))
    assert "MARK_OLD" in read(case, "ingest")
    case.reads = 0
    monkeypatch.setattr(pdf_input, "SNAPSHOT_LIMIT", len(case.blob) - 1)
    for action in ("text", "locate", "ingest"):
        body = read(case, action)
        assert "OLD chart." in body
        assert "MARK_" not in body
    assert case.reads == 0
    assert case.sent == ["OLD"]
