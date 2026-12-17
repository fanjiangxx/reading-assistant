"""The table shortcut must agree with the caller's complete scope."""

from contextlib import nullcontext
from types import SimpleNamespace
from unittest.mock import Mock

import pymupdf
import pytest
from test_passage_preflight import negative
from test_service_chain import VERSION, read, sample, session, submit
from test_service_chain import authenticated as authenticated
from test_service_chain import catalog as catalog
from test_service_chain import desk as desk
from test_service_chain import media as media
from test_service_chain import offline as offline
from test_service_chain import shared_thread as shared_thread

import expand_hits
import pipeline
import retrieve
import table_calc

A, B = "north.pdf", "south.pdf"
QUESTION = "2024 年折旧同比增长多少？"
HEADER = ["项目", "2024年金额", "2023年金额"]
DEFAULT = [["折旧", "72", "60"]]


def page(rows=DEFAULT, *, label="单位：万元", columns=HEADER):
    grid = SimpleNamespace(bbox=(0, 60, 200, 180), extract=lambda: [columns, *rows])
    return SimpleNamespace(find_tables=lambda: SimpleNamespace(tables=[grid]), get_text=lambda **_: label)


@pytest.fixture
def route(tmp_path, monkeypatch):
    for name in (A, B):
        (tmp_path / name).write_bytes(b"%PDF-1.4")
    monkeypatch.setattr(table_calc, "_DATA_DIRS", (tmp_path,))
    ctx = SimpleNamespace(pages=[page()], seen=[], packets=[], paths=[])
    rows = [dict(doc_id=d, id=f"row_{i}", page=1, text=f"scope{i}") for i, d in enumerate((A, B))]

    def opened(path):
        ctx.paths.append(path.name)
        return nullcontext(ctx.pages)

    def search(query, *, doc_ids, k):
        ctx.seen.append((query, doc_ids))
        return [r for r in rows if r["doc_id"] in doc_ids]

    def stream(hits, problem, *, passage, **options):
        ctx.packets.append((problem, [r["doc_id"] for r in hits], passage))
        yield "", "依据 [" + hits[0]["id"] + " p.1]"

    monkeypatch.setattr(table_calc.pymupdf, "open", opened)
    monkeypatch.setattr(retrieve, "ensure_bm25", lambda chunks: None)
    monkeypatch.setattr(retrieve, "search_bm25", search)
    monkeypatch.setattr(retrieve, "ensure_indexed", lambda chunks: None)
    monkeypatch.setattr(retrieve, "load_chunks", lambda: rows)
    monkeypatch.setattr(expand_hits, "load_chunks", lambda: rows)
    monkeypatch.setenv("FINRAG_PAGE_EXPAND", "0")
    monkeypatch.setenv("FINRAG_RETRIEVE_MODE", "bm25")
    monkeypatch.setattr(pipeline, "_iter_pieces", stream)
    return ctx


def ask(mode, problem=QUESTION, **kw):
    if mode == "batch":
        result = pipeline.run_once(problem, doc_id=A, **kw)
        hits, answer, method = result["hits"], result["answer"], result["rewrite_method"]
    else:
        hits, stream, meta = pipeline.begin_ask(problem, doc_id=A, **kw)
        answer = "".join(piece for ok, _, piece in stream if ok)
        method = meta["rewrite_method"]
    print("TABLE", mode, problem, method, [h["doc_id"] for h in hits], answer)
    return hits, answer, method


@pytest.mark.parametrize("mode", ["batch", "stream"])
def test_unique_table_no_generation(route, mode):
    hits, answer, method = ask(mode)
    assert method == "table"
    assert "20.00%" in answer
    assert len(hits) == 1
    assert hits[0]["doc_id"] == A
    assert hits[0]["page"] == 1
    assert "万元" in hits[0]["text"]
    assert route.paths == [A]
    assert not route.seen
    assert not route.packets


@pytest.mark.parametrize("mode", ["stream", "batch"])
@pytest.mark.parametrize("scope", [[A, B], [B, A], [B]])
def test_explicit_scope_has_priority(route, mode, scope):
    hits, _, method = ask(mode, doc_ids=scope)
    assert method == "plain"
    assert not route.paths
    assert route.seen == [(QUESTION, scope)]
    assert {h["doc_id"] for h in hits} == set(scope)
    assert route.packets == [(QUESTION, [r["doc_id"] for r in hits], None)]


@pytest.mark.parametrize("mode", ["batch", "stream"])
def test_passage_survives(route, mode):
    passage = "以下另表为只含设备的分部口径"
    hits, _, method = ask(mode, passage=passage)
    assert method == "plain"
    assert not route.paths
    assert route.seen == [(passage + " " + QUESTION, [A])]
    assert [h["doc_id"] for h in hits] == [A]
    assert route.packets == [(QUESTION, [A], passage)]


@pytest.mark.parametrize("mode", ["batch", "stream"])
@pytest.mark.parametrize("question", [
    "原材料、折旧成本金额？", "折旧、原材料成本金额？",
    "2024 年与 2023 年折旧同比？", "2023 年与 2024 年折旧同比？",
    "2024 年与 2023 年折旧成本金额？", "2023 年与 2024 年折旧成本金额？",
    "2021 年折旧同比？", "折旧金额（单位：亿元）",
])
def test_no_invented_subject_or_period(route, mode, question):
    route.pages = [page([*DEFAULT, ["原材料", "45", "30"]])]
    hits, _, method = ask(mode, question)
    assert method == "plain"
    assert route.seen == [(question, [A])]
    assert route.packets == [(question, [A], None)]
    assert hits[0]["text"] == "scope0"


@pytest.mark.parametrize("mode", ["batch", "stream"])
@pytest.mark.parametrize("pages", [
    [page(), page([["折旧", "45", "30"]])],
    [page([["折旧", "45", "30"]]), page()],
    [page([*DEFAULT, ["折旧", "45", "30"]])],
    [page(), page(label="")],
    [page(label="单位：元 单位：万元")],
    [page(label="单位：元/吨")],
    [page(columns=["项目", "2024年金额（元）", "2023年金额（万元）"])],
    [page(label="")], [page([["折旧", "100", "0"]])],
    [page(columns=["项目", "2024年金额", "2021年金额"])],
])
def test_ambiguous_or_undefined_calculation(route, mode, pages):
    route.pages = pages
    _, answer, method = ask(mode)
    assert method == "plain"
    assert "依据" in answer
    assert route.seen == [(QUESTION, [A])]
    assert route.packets == [(QUESTION, [A], None)]


@pytest.mark.parametrize("missing", [True, False])
def test_bound_selection_must_match_main_text(media, missing):
    for n, name in enumerate((A, B), 1):
        submit(media.api, sample(name, n)[0], name)
    main = read(media.api, "text", A)
    other = read(media.api, "text", B)
    assert main.status_code == 200
    assert other.status_code == 200
    ref = session(media.api, A)
    passage = (main if missing else other).json()["text"].splitlines()[0]
    assert (passage in main.json()["text"]) is missing
    query = dict(**ref, problem=QUESTION, doc_ids=B, passage=passage)
    headers = {} if missing else {VERSION: main.headers[VERSION]}
    negative(media, ref, lambda: media.api.get("/ask", params=query, headers=headers))
    assert not media.outgoing


def test_bound_request_uses_only_authorized_versions(media, monkeypatch):
    old_disk = Mock(side_effect=AssertionError("legacy table lookup"))
    monkeypatch.setattr(table_calc, "resolve_doc_path", old_disk)
    api = media.api
    for n, name in enumerate((A, B), 1):
        submit(api, sample(name, n)[0], name)
    page = read(api, "text", A)
    assert page.status_code == 200
    selection = page.json()["text"].splitlines()[0]
    assert "Edition 1 page 1" in selection
    headers = {VERSION: page.headers[VERSION]}
    query = dict(problem=QUESTION, doc_id=A, doc_ids=B, passage=selection)
    answer = api.get("/ask", params=query, headers=headers)
    assert answer.status_code == 200
    assert "data: ok" in answer.text
    message, = media.outgoing
    assert f"用户框选段落：\n{selection}\n\n" in message
    assert all(f"Edition {n} page 1" in message for n in (1, 2))
    media.deny.add((7, "books"))
    denied = api.get("/ask", params=query, headers=headers)
    assert "data: ok" not in denied.text
    assert len(media.wire) == 1
    old_disk.assert_not_called()


@pytest.mark.parametrize("mode", ["batch", "stream"])
def test_real_pdf_grid(tmp_path, monkeypatch, mode):
    with pymupdf.open() as pdf:
        sheet = pdf.new_page()
        sheet.insert_text((42, 68), "单位：万元", fontname="china-s")
        for x in [40, 160, 280, 400]:
            sheet.draw_line((x, 80), (x, 160))
        for y in [80, 120, 160]:
            sheet.draw_line((40, y), (400, y))
        for r, cells in enumerate([HEADER, *DEFAULT]):
            for c, value in enumerate(cells):
                sheet.insert_text((50 + c * 120, 105 + r * 40), value, fontname="china-s")
        (tmp_path / A).write_bytes(pdf.tobytes())
    monkeypatch.setattr(table_calc, "_DATA_DIRS", (tmp_path,))
    forbidden = Mock(side_effect=AssertionError("unexpected extra request"))
    for attr in ("retrieve", "rewrite_for_retrieve", "generate"):
        monkeypatch.setattr(pipeline, attr, forbidden)
    hits, answer, method = ask(mode, doc_ids=[A])
    assert method == "table"
    assert hits[0]["page"] == 1
    assert "20.00%" in answer
    forbidden.assert_not_called()
