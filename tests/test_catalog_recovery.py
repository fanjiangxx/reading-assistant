"""Publication authority, notification loss, and recovery by the original job identity."""

import json
from dataclasses import replace

import pytest
from catalog_memory import catalog as catalog
from catalog_memory import prepare, request
from publication_transport import desk as desk
from publication_transport import shared_thread as shared_thread

from job_state import LEASE_SECONDS, Pending


@pytest.mark.parametrize("change_source", [False, True])
def test_sealed_mysql_json_readback(desk, monkeypatch, change_source):
    original = desk.db.lookup

    def lookup(*args, **kwargs):
        row = original(*args, **kwargs)
        if row and row.phase == "sealed":
            fields = json.loads(row.manifest)
            if change_source:
                fields["source"] = "0" * 64
            return replace(row, manifest=json.dumps(dict(reversed(fields.items()))))
        return row

    monkeypatch.setattr(desk.db, "lookup", lookup)
    if change_source:
        with pytest.raises(Pending):
            desk.service.put("sample.txt", b"Ferry at seven thirty.")
        assert not desk.db.snapshot().live
    else:
        assert desk.service.put("sample.txt", b"Ferry at seven thirty.")
        assert desk.new().view({"sample.txt"}).read("sample.txt").source == b"Ferry at seven thirty."


def test_seven_proven_conflicts_settle_individually(catalog):
    api, memory = catalog
    stale = [prepare(api, request(api, f"first{i}"), b"A") for i in range(3)]
    winner = api.publish(prepare(api, request(api, "current", b"O"), b"O"))
    for op, data in (("put", b"A"), ("delete", b"O"), ("rebuild", b"O"), ("delete", b"X")):
        stale.append(prepare(api, request(api, f"late{len(stale)}", data, winner.generation, action=op), data))
    current = api.publish(prepare(api, request(api, "change", b"B", winner.generation), b"B"))
    for candidate in stale:
        with pytest.raises(api.Conflict):
            api.publish(candidate)
    assert [api.status(c.request) for c in stale] == ["failed"] * 7
    for candidate in stale:
        assert api.receipt(candidate.request) is None
        assert memory.execute("SELECT phase FROM catalog_versions WHERE generation=?",
                              (candidate.generation,)).fetchone() == ("frozen",)
    assert api.snapshot().live == (current,)
    assert api.snapshot().revision == 2


def test_conflict_is_not_permission_to_finish_foreign_or_expired_attempt(catalog):
    api, memory = catalog
    stale = prepare(api, request(api), b"A")
    api.publish(prepare(api, request(api, "other", b"B"), b"B"))
    for invalid in (replace(stale, owner="9" * 32), replace(stale, number=3)):
        with pytest.raises(api.Conflict):
            api.publish(invalid)
    assert api.status(stale.request) == "running"
    memory.now += LEASE_SECONDS
    with pytest.raises(api.Conflict):
        api.publish(stale)
    latest = api.claim(stale.request)
    with pytest.raises(api.Conflict):
        api.publish(stale)
    assert api.status(latest.request) == "running"
    assert api.resolve_conflict(latest)
    assert api.status(latest.request) == "failed"


def test_conflict_read_unknown_does_not_freeze(catalog):
    api, memory = catalog
    stale = prepare(api, request(api), b"A")
    api.publish(prepare(api, request(api, "other", b"B"), b"B"))
    fault = memory.interrupt_once("SELECT revision FROM catalog_clock", TimeoutError)
    with pytest.raises(Pending):
        api.publish(stale)
    fault.assert_called_once()
    assert api.status(stale.request) == "running"


def test_real_synthetic_pdf_recovery_and_cold_read(desk, monkeypatch):
    from unittest.mock import Mock

    import pymupdf

    import ocr
    import vlm_caption as vlm

    with pymupdf.open() as pdf:
        pdf.new_page()
        data = pdf.tobytes()
    ask = Mock(return_value="caption")
    scan = Mock(return_value="synthetic")
    monkeypatch.setattr(ocr, "ocr_enabled", lambda: True)
    monkeypatch.setattr(ocr, "ocr_available", lambda: True)
    monkeypatch.setattr(ocr, "_run_tesseract", scan)
    monkeypatch.setattr(vlm, "caption_enabled", lambda: True)
    monkeypatch.setattr(vlm, "_max_pages", lambda: 1)
    monkeypatch.setattr(vlm, "_MODEL", lambda: "fake")
    monkeypatch.setattr(vlm, "_ask_vlm", ask)
    monkeypatch.setattr(vlm, "looks_like_chart", lambda *a, **kw: True)
    monkeypatch.setattr(vlm, "_writer_lock", lambda *a: pytest.fail("shared caption target"))
    monkeypatch.setattr(ocr, "snapshot_cache_file", lambda *a: pytest.fail("shared OCR target"))
    name = "chart.pdf"
    receipt = desk.service.put(name, data)
    desk.files.opens.clear()
    cold = desk.new().view({name})
    item = cold.read(name)
    assert item.source == data
    assert "caption" in item.chunks[0]["text"]
    assert json.loads(item.derivatives["captions"])["pages"] == {"1": "caption"}
    assert json.loads(item.derivatives["ocr"])["pages"] == {"1": "synthetic"}
    assert all(mode == "rb" and path.parent.name == receipt.generation for path, mode in desk.files.opens)
    scan.assert_called_once()
    ask.assert_called_once()
    desk.service.rebuild(name)
    assert cold.read(name).derivatives == item.derivatives
    ask.assert_called_once()


def test_source_name_bound_preview_without_external_converter(desk, monkeypatch):
    from contextlib import nullcontext
    from types import SimpleNamespace

    import pdf_preview
    from pdf_input import private_parse

    name = "plan.docx"
    job = desk.service.submit("office", name, b"document")
    candidate = desk.db.claim(job)
    source = desk.service.objects.materialize(candidate, b"document")
    output = desk.files.root / "converter"
    output.mkdir()
    derived = output / source.with_suffix(".pdf").name
    desk.files.files[derived] = b"rendered"
    monkeypatch.setattr(pdf_preview, "_soffice", lambda: "offline")
    monkeypatch.setattr(pdf_preview.tempfile, "TemporaryDirectory", lambda **_: nullcontext(output))
    monkeypatch.setattr(pdf_preview, "_convert", lambda *a: (output, SimpleNamespace(returncode=0)))
    with private_parse(candidate, source) as parts:
        target = pdf_preview.ensure_preview(source, name)
    assert target == source.with_suffix(".pdf")
    assert desk.files.files[target] == parts["preview"] == b"rendered"
    assert desk.files.files[source] == b"document"
    with pytest.raises(FileExistsError), private_parse(candidate, source):
        pdf_preview.ensure_preview(source, name)


def test_redis_client_only_transmits_notifications(desk, monkeypatch):
    from collections import Counter

    import redis
    from publication_transport import run_one, send
    from redis.driver_info import DriverInfo
    from test_job_wire import Wire

    import job_queue

    class NoticeWire(Wire):
        def request(self, command, *args, **kwargs):
            if command in {"LPUSH", "LREM"}:
                self.calls[command] += 1
                payload = args[-1].decode() if isinstance(args[-1], bytes) else args[-1]
                self.pending.append(getattr(self.q, command.lower())(*args[:-1], payload))
            else:
                super().request(command, *args, **kwargs)

    calls = Counter()

    def offline(decode):
        client = redis.Redis.from_url("redis://synthetic.invalid/0", decode_responses=decode,
                                      driver_info=DriverInfo(lib_version=redis.__version__))
        pool = client.connection_pool
        pool.get_connection = lambda *a, **kw: NoticeWire(desk.q, pool, calls, decode).conn
        pool.release = lambda c: None
        return client

    client = offline(True)
    monkeypatch.setattr(job_queue.cache, "client", lambda: client)
    monkeypatch.setattr(job_queue, "_blocking_conn", offline(False))
    job_id = send(desk, b"content")
    raw, = desk.q.pending
    assert "content" not in raw
    assert "unit.txt" not in raw
    run_one(desk, monkeypatch)
    assert desk.db.lookup(job_id).status == "ready"
    assert calls == {"BLMOVE": 1, "LMOVE": 1, "LPUSH": 1, "LREM": 1}
    assert desk.q.acks[raw] == 1
    assert not desk.q.jobs


def test_blocking_consumer_respects_off(desk, monkeypatch):
    import job_queue
    import worker

    monkeypatch.setattr(job_queue.cache, "mode", lambda: "off")
    worker.main(desk.service)
    assert not desk.q.calls
    assert not desk.db.snapshot().live
