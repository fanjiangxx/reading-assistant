"""Synthetic canonical pages, real expansion, HTTP bodies, stored evidence and replay."""

import json
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient
from publication_sample import published_library
from test_published_pages import directory, read, submit

import book_view
import expand_hits
import ingest_pdf
import main
import pipeline
import practice_sources
import reindex
import session_store
import store
from source_identity import digest
from tests import test_answer_evidence as p
from tests.test_output_limit import text_stream
from tests.test_prompt_windows import decode, pair

lab = p.lab
desk = p.desk
Z = "经复核后该批设备中" + "典" * 71
FALSE = Z + "\n" + Z
RIGHT = "光伏容量为37千瓦"
LEFT = "观测记录🛰️e\u0301"
SINGLE = "甲" * (520 - len(LEFT)) + LEFT + Z + "中" * 200 + RIGHT + "乙" * (320 - len(RIGHT))
BOTH = SINGLE[:600] + "\n" + SINGLE[520:]


@pytest.fixture
def page(desk, monkeypatch):
    monkeypatch.setenv("FINRAG_PAGE_EXPAND_CHARS", "1800")
    monkeypatch.setenv("FINRAG_PAGE_EXPAND_NEIGHBORS", "2")
    monkeypatch.setenv("FINRAG_PAGE_EXPAND", "1")
    monkeypatch.setenv("FINRAG_CHUNK_MODE", "fixed")
    monkeypatch.setenv("FINRAG_CHUNK_SIZE", "600")
    monkeypatch.setenv("FINRAG_CHUNK_OVERLAP", "80")
    desk.client = TestClient(main.app)
    desk.client.app.dependency_overrides.clear()
    p.login(desk.client, 1)
    desk.rid = 0
    desk.raw = SINGLE
    desk.reads = []

    def units(doc):
        desk.reads.append(doc)
        return [(3, desk.raw if doc == "A" else p.B["text"])]

    monkeypatch.setattr(book_view, "_load_units", units)
    legacy(desk)
    monkeypatch.setattr(pipeline, "retrieve", lambda *a, **kw: [desk.chunks[i] for i in (0, -1, 1)])
    yield desk
    desk.client.close()


def legacy(d, first=1):
    d.chunks = [dict(p.A, id=f"A_{i:03}", text=text)
                for i, text in enumerate(ingest_pdf.split_text(SINGLE), first)] + [dict(p.B)]


def ask(d, quote=FALSE, rid="first"):
    before = len(d.bodies)
    result = p.graph(d, p.first(d, quote + " [" + d.chunks[0]["id"] + " p.3]。", rid=rid))
    assert len(d.bodies) == before + 1
    message = d.bodies[-1]["messages"][-1]["content"]
    assert [x["text"] for x in p.history(d)[-1]["hits"]] == [s["text"] for s in result["sources"]]
    return result, message


def review(d, graph, source, quote, status=200):
    prev = p.history(d)
    before = len(d.bodies)
    d.plan.append(text_stream(f"复核 [{source} p.3]。", "stop"))
    request = p.review(d, graph, selections=[dict(source_id=source, quote=quote)], rid=f"r{d.rid}")
    d.rid += 1
    response = d.client.post(p.POST, json=request)
    if d.plan:
        d.plan.pop()
    assert response.status_code == status
    assert len(d.bodies) == before + int(status == 200)
    if status != 200:
        assert p.history(d) == prev
        return None
    child = p.graph(d, response)
    assert child["sources"][0]["text"] == quote
    assert quote in d.bodies[-1]["messages"][1]["content"]
    assert child["parent_turn_id"] == graph["turn_id"]
    return child


@pytest.mark.parametrize(("first", "raw"), [(1, SINGLE), (901, SINGLE), (901, BOTH)])
def test_two_identical_chunks_do_not_prove_page_continuity(page, first, raw):
    page.raw = raw
    legacy(page, first)
    with published_library() as (medium, pair, mp):
        name = "A.txt"

        def original_ids(path, *, doc_id):
            assert doc_id == name
            assert path.read_bytes() == raw.encode()
            return [dict(chunk, doc_id=doc_id, page=1) for chunk in page.chunks[:2]]

        mp.setattr(reindex, "ingest_path", original_ids)
        submit(pair.api, raw.encode(), name)
        version = directory(pair.api)[name]
        assert read(pair.api, "text", name, version).json()["text"] == raw
        for chunk in page.chunks[:2]:
            loc = read(pair.api, "locate", name, version, chunk_id=chunk["id"]).json()
            assert raw[loc["start"]:loc["end"]] == chunk["text"]
            assert loc["start"] == raw.index(chunk["text"])
        assert medium.db.publish.call_count == 1
        pair.deny.add((7, "books"))
        assert read(pair.api, "text", name, version).status_code == 403
    page.reads.clear()
    g, message = ask(page)
    assert message.count(FALSE) == raw.count(FALSE)
    assert [x["text"] for x in g["sources"]] == [raw, p.B["text"], raw]
    assert list(decode(message).values()) == [raw, raw]
    assert page.reads.count("A") <= 1
    for row in page.chunks[:2]:
        review(page, g, row["id"], FALSE, 200 if raw == BOTH else 409)
        review(page, g, row["id"], Z, 409 if raw == BOTH else 200)
    review(page, g, page.chunks[1]["id"], RIGHT)
    if raw == SINGLE:
        review(page, g, page.chunks[0]["id"], LEFT + Z + "中中")


def test_window_clipping_never_grants_other_end(page, monkeypatch):
    monkeypatch.setenv("FINRAG_PAGE_EXPAND_CHARS", "640")
    g, message = ask(page)
    assert FALSE not in message
    assert not decode(message)
    a, _, b = g["sources"]
    assert a["text"] == SINGLE[:640]
    assert b["text"] == SINGLE[-640:]
    review(page, g, a["id"], RIGHT, 409)
    review(page, g, b["id"], SINGLE[:525], 409)
    for x in [a, b]:
        review(page, g, x["id"], FALSE, 409)
        review(page, g, x["id"], Z)


def test_previous_newline_joined_card_cannot_certify_join(page):
    g, _ = ask(page)
    rows = json.loads(json.dumps(p.history(page)))
    stored = rows[-1]["meta"]["evidence_v1"]
    for hit, source in zip(rows[-1]["hits"][::2], stored["sources"][::2], strict=True):
        source.update(text=BOTH, end=len(BOTH), version=digest(BOTH))
        hit.clear()
        hit.update(id=source["id"], doc_id="A", page=3, text=BOTH, expanded=True)
    session_store._sessions[page.sid] = rows
    for chunk in page.chunks[:2]:
        review(page, g, chunk["id"], FALSE, 409)
        review(page, g, chunk["id"], RIGHT)
    page.chunks[1]["text"] += "变"
    review(page, g, "A_001", RIGHT, 409)
    assert p.history(page)[1]["meta"]["evidence_v1"] == stored


def indexed(mp, text):
    mp.setattr(Path, "exists", lambda path: True)
    mp.setattr(Path, "read_text", lambda path, **kw: text)
    rows = ingest_pdf.ingest_text(Path("synthetic.md"), doc_id="A")
    return json.loads(json.dumps(rows))


def test_persisted_ranges_and_exact_native_reconstruction(page, monkeypatch):
    with monkeypatch.context() as mp:
        rows = indexed(mp, SINGLE)
    assert [c["text"] for c in rows] == [r["text"] for r in page.chunks[:2]]
    assert [(c["page_span"]["start"], c["page_span"]["end"]) for c in rows] == [(0, 600), (520, 1120)]
    page.chunks = rows + [dict(p.B)]
    monkeypatch.setattr(pipeline, "retrieve", lambda *a, **kw: [
        {k: r[k] for k in ("doc_id", "page", "id", "text")} for r in rows])
    g, message = ask(page)
    assert message.count(SINGLE) == 1
    assert FALSE not in message
    assert [s["text"] for s in g["sources"]] == [SINGLE, SINGLE]
    review(page, g, "A_001", LEFT + Z + "中中")
    review(page, g, "A_002", FALSE, 409)
    assert not page.reads


def test_same_visible_bytes_changed_page_version_invalidates_review(page):
    g, _ = ask(page)
    page.raw += "新版本"
    review(page, g, "A_001", RIGHT, 409)


def test_no_page_without_proof_keeps_fragments_apart(page):
    page.raw = ""
    g, message = ask(page)
    assert FALSE not in message
    for r in g["sources"][::2]:
        assert FALSE not in r["text"]
        assert RIGHT in r["text"]
        review(page, g, r["id"], FALSE, 409)
        review(page, g, r["id"], RIGHT)


def test_complete_non_overlapping_page_still_reused(page):
    page.chunks = pair()
    page.raw = "\n".join(h["text"] for h in page.chunks[:2])
    g, message = ask(page)
    assert len(page.raw) == 1266
    assert message.count(page.raw) == 1
    assert list(decode(message).values()) == [page.raw, page.raw]
    assert all(s["provided"] for s in g["sources"])


def test_legacy_display_coordinates_and_independent_picks(page, monkeypatch):
    def unavailable(doc):
        raise FileNotFoundError

    monkeypatch.setattr(book_view, "_load_units", unavailable)
    page.chunks = [dict(row) for row in (p.A, p.EXTRA, p.B)]
    monkeypatch.setattr(pipeline, "retrieve", lambda *a, **kw: page.chunks[::2])
    g, message = ask(page, "含其他费用")
    a = g["sources"][0]
    assert a["text"] == p.A["text"] + "\n" + p.EXTRA["text"]
    assert "分段边界" in message
    selections = [dict(source_id=a["id"], quote=q) for q in ("含其他费用。", "本期金额为12元。")]
    for i, picks in enumerate([[], selections, selections[::-1]]):
        page.plan.append(text_stream(p.REVIEW, "stop"))
        request = p.review(page, g, selections=picks, rid=f"group{i}")
        child = p.graph(page, page.client.post(p.POST, json=request))
        assert child["selections"] == picks
        if not picks:
            assert "分段边界" in page.bodies[-1]["messages"][1]["content"]
            assert child["sources"][0]["text"] == a["text"]
            continue
        first, second = child["sources"]
        assert first["id"] != second["id"]
        assert {w["parent_source_id"] for w in (first, second)} == {a["id"]}
        assert sorted((w["start"], w["end"]) for w in (first, second)) == [(0, 9), (20, 26)]
        assert [a["text"][w["start"]:w["end"]] for w in (first, second)] == [q["quote"] for q in picks]
    review(page, g, a["id"], "另有补充。\n含其他费用。", 409)
    assert len(page.bodies) == 4


def test_cache_preserves_offsets_without_copying_the_page(page, monkeypatch):
    with monkeypatch.context() as mp:
        rows = indexed(mp, SINGLE)
    cache = MagicMock()
    scratch = cache.with_suffix.return_value
    monkeypatch.setattr(store, "_CACHE_FILE", cache)
    store._write_disk(["test"], rows)
    scratch.replace.assert_called_once_with(cache)
    encoded = scratch.write_text.call_args.args[0]
    assert SINGLE not in encoded
    cache.read_text.return_value = encoded
    loaded = store._read_disk(["test"])
    assert loaded == rows
    assert store._read_disk(["different"]) is None
    hits = expand_hits.expand_hits_same_page(loaded, chunks=loaded)
    assert [h["text"] for h in hits] == [SINGLE, SINGLE]
    assert not page.reads


@pytest.mark.parametrize("bad", ["order", "version", "offset", "doc", "page", "text", "missing"])
def test_untrusted_coordinates_do_not_join(page, monkeypatch, bad):
    with monkeypatch.context() as mp:
        rows = indexed(mp, SINGLE)
        other = indexed(mp, SINGLE + "新增文字")
    if bad == "order":
        rows.reverse()
    elif bad == "version":
        rows[1] = other[1]
    elif bad == "offset":
        rows[1]["page_span"]["start"] = 521
    elif bad in {"doc", "page"}:
        rows[1]["doc_id" if bad == "doc" else "page"] = "elsewhere" if bad == "doc" else 2
    elif bad == "text":
        rows[1]["text"] = "误" + rows[1]["text"][1:]
    else:
        del rows[1]["page_span"]
    hits = expand_hits.expand_hits_same_page(rows, chunks=rows)
    for i, hit in enumerate(hits):
        assert rows[i]["text"] in hit["text"]
        assert SINGLE not in hit["text"]
        assert FALSE not in hit["text"]
    assert not page.reads


def test_new_window_proof_survives_nested_review_and_ownership_changes(page):
    g, _ = ask(page)
    quote = LEFT + Z + "中中"
    r1 = review(page, g, "A_001", quote)
    r2 = review(page, r1, "A_001", LEFT)
    p.login(page.client, 2)
    request = p.review(page, g, selections=[dict(source_id="A_001", quote=quote)])
    assert page.client.post(p.POST, json=request).status_code == 404
    p.login(page.client, 1)
    page.raw += "变"
    review(page, r2, "A_001", LEFT, 409)
    assert len(page.bodies) == 3


@pytest.mark.parametrize("suffix", ["\n【图表说明】图中只有两列", "\n\n【表格】\n| 表头 |", "\n【表格结构】数据"])
def test_supplements_cannot_be_claimed_as_running_prose(page, suffix, monkeypatch):
    page.chunks[0]["text"] = "正文结尾在此" + suffix
    page.chunks = page.chunks[::2]
    monkeypatch.setattr(pipeline, "retrieve", lambda *a, **kw: page.chunks[:1])
    g, _ = ask(page, "正文结尾在此")
    review(page, g, "A_001", "正文结尾在此" + suffix, 409)
    review(page, g, "A_001", "正文结尾在此")
    review(page, g, "A_001", suffix.strip())


def test_native_pdf_from_one_read_no_extra_scan_or_caption(page, monkeypatch):
    reads = []

    @contextmanager
    def pages(path, *, captions, enhance):
        reads.append((captions, enhance))
        yield [(None, ("第一段", False)), (None, ("第二段", False)), (None, (SINGLE, True))]

    with monkeypatch.context() as mp:
        mp.setattr(ingest_pdf, "pdf_pages", pages)
        mp.setattr(Path, "exists", lambda path: True)
        rows = ingest_pdf.ingest_pdf(Path("synthetic.pdf"), "A", enhance=False)
    assert rows[-1]["kind"] == "ocr"
    assert rows[-1]["page_span"]["start"] == 520
    page.chunks = rows[-2:] + [p.B]
    g, message = ask(page)
    assert message.count(SINGLE) == 1
    review(page, g, "A_003", FALSE, 409)
    ref = dict(sid=page.sid, turn_id=g["turn_id"], source_id="A_003")
    assert practice_sources.resolve(1, dict(ref, quote=RIGHT)).text == RIGHT
    assert reads == [(True, False)]
    assert not page.reads


def test_native_repeat_cut_ignores_first_equal_occurrence(page, monkeypatch):
    with monkeypatch.context() as mp:
        rows = indexed(mp, BOTH)
    hits = expand_hits.expand_hits_same_page(rows, chunks=rows)
    assert [hit["text"] for hit in hits] == [BOTH] * len(rows)
    assert hits[0]["text"].count(FALSE) == 1


def test_old_trimmed_card_preserves_block_local_text(page):
    page.chunks[0]["text"] = "    左侧材料   "
    page.chunks[1]["text"] = "   右侧材料  "
    page.raw = "缺少相邻位置"
    g, _ = ask(page)
    rows = json.loads(json.dumps(p.history(page)))
    msg = rows[-1]
    display = "左侧材料\n右侧材料"
    msg["hits"][0] = dict(p.A, text=display, expanded=True)
    msg["meta"]["evidence_v1"]["sources"][0].update(text=display, end=len(display), version=digest(display))
    session_store._sessions[page.sid] = rows
    review(page, g, "A_001", display, 409)
    review(page, g, "A_001", "右侧材料")


def test_old_merged_full_window_must_not_be_reissued_as_a_group(page):
    g, _ = ask(page)
    rows = json.loads(json.dumps(p.history(page)))
    msg = rows[-1]
    for hit, source in zip(msg["hits"][::2], msg["meta"]["evidence_v1"]["sources"][::2], strict=True):
        hit.pop("window_proof")
        hit["text"] = BOTH
        source.update(text=BOTH, end=len(BOTH), version=digest(BOTH))
    session_store._sessions[page.sid] = rows
    request = p.review(page, g, selections=[])
    page.plan.append(text_stream(p.REVIEW, "stop"))
    assert page.client.post(p.POST, json=request).status_code == 409
    assert len(page.bodies) == 1


def test_recursive_separated_by_original_whitespace(page, monkeypatch):
    monkeypatch.setenv("FINRAG_CHUNK_MODE", "recursive")
    monkeypatch.setenv("FINRAG_CHUNK_SIZE", "80")
    monkeypatch.setenv("FINRAG_CHUNK_OVERLAP", "0")
    text = "首段" + "🛰" * 59 + "\n" + "次段" + "图" * 55
    with monkeypatch.context() as mp:
        rows = indexed(mp, text)
    assert len(rows) == 2
    windows = expand_hits.expand_hits_same_page(rows, chunks=rows)
    assert [w["text"] for w in windows] == [text, text]
