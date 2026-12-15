"""Frozen display coordinates and verifiable boundaries are separate contracts."""

import json
from unittest.mock import Mock

import pytest

import book_view
import ingest_pdf
import pipeline
import session_store
from tests import test_answer_evidence as p
from tests import test_page_continuity as pc
from tests.test_output_limit import text_stream

lab, desk, page = pc.lab, pc.desk, pc.page
ERROR = "X-FinRAG-Evidence-Error"
X, Y, Z = (s.ljust(202, pad) for s, pad in zip(("供水区", "供气区", "排水区"), "甲乙丙", strict=True))
HEAD = "设施明细".ljust(410, "序")
PAIRS = [(X + "\n" + Y, Z), (X, Y + "\n" + Z)]


def rows(mp, version):
    mp.setattr(book_view, "_load_units", Mock(side_effect=FileNotFoundError))
    mp.setenv("FINRAG_CHUNK_MODE", "recursive")
    result = []
    raw = "\n\n".join((HEAD, *PAIRS[version]) * 2)
    assert len(raw) == 2044
    ingest_pdf._append_page(result, "A", 3, raw)
    assert [c["text"] for c in result] == [HEAD, *PAIRS[version]] * 2
    assert all("page_span" not in c for c in result)
    return json.loads(json.dumps(result))


def reject(d, graph, quote, kind):
    prev = p.history(d)
    calls = len(d.bodies)
    pick = dict(source_id=graph["sources"][0]["id"], quote=quote)
    d.plan.append(text_stream(p.REVIEW, "stop"))
    response = d.client.post(p.POST, json=p.review(d, graph, rid="reject", selections=[pick]))
    if d.plan:
        d.plan.pop()
    assert (response.status_code, len(d.bodies) - calls, len(p.history(d)) - len(prev)) == (409, 0, 0)
    assert response.headers[ERROR] == kind
    assert p.history(d) == prev


def first(d, mp, answer):
    mp.setattr(pipeline, "retrieve", lambda *a, **kw: [dict(p.A, text=d.chunks[0]["text"])])
    graph = p.graph(d, p.first(d, answer + " [A_001 p.3]。"))
    session_store._sessions[d.sid] = json.loads(json.dumps(p.history(d)))
    return graph


@pytest.mark.parametrize("v", [0, 1])
@pytest.mark.parametrize("whole", [False, True])
def test_equal_display_does_not_authorize_changed_page(page, monkeypatch, v, whole):
    page.chunks = rows(monkeypatch, v)
    bad = PAIRS[1-v][1-v]
    graph = first(page, monkeypatch, bad)
    assert graph["sources"][0]["text"] == "\n".join((HEAD, X, Y, Z))
    page.chunks = rows(monkeypatch, 1-v)
    reject(page, graph, HEAD if whole else bad, "stale" if whole else "discontinuous")


@pytest.mark.parametrize(("v", "cuts"), [(0, [410, 816]), (1, [410, 613])])
def test_real_line_break_and_group_replay(page, monkeypatch, v, cuts):
    page.chunks = rows(monkeypatch, v)
    good = PAIRS[v][v]
    graph = first(page, monkeypatch, good)
    page.plan.append(text_stream("核对 [A_001 p.3]。", "stop"))
    child = p.graph(page, page.client.post(p.POST, json=p.review(page, graph, selections=[])))
    for g, packet, index in ((graph, page.bodies[0], -1), (child, page.bodies[1], 1)):
        assert g["sources"][0]["window_breaks"] == cuts
        wire = packet["messages"][index]["content"]
        assert f"第1项第{cuts[0]},{cuts[1]}位" in wire
        assert f"[0,410)、[411,{cuts[1]})、[{cuts[1]+1},1019)" in wire
        reject(page, g, PAIRS[1-v][1-v], "discontinuous")
        accepted = pc.review(page, g, "A_001", good)
        assert accepted["sources"][0]["window_breaks"] == []


def test_old_display_with_missing_page_cannot_borrow_new_continuity(page, monkeypatch):
    monkeypatch.setattr(book_view, "_load_units", Mock(side_effect=FileNotFoundError))
    graph = first(page, monkeypatch, pc.FALSE)
    page.raw = pc.BOTH
    monkeypatch.setattr(book_view, "_load_units", lambda doc: [(3, page.raw)])
    reject(page, graph, pc.FALSE, "discontinuous")
    pc.review(page, graph, "A_001", pc.RIGHT)
    original = p.history(page)[1]["meta"]["evidence_v1"]
    for src in original["sources"]:
        src.pop("window_breaks", None)
        src.pop("fragment_proof", None)
    session_store._sessions[page.sid][1]["meta"]["evidence_v1"] = original
    reject(page, graph, pc.FALSE, "discontinuous")
    pc.review(page, graph, "A_001", pc.RIGHT)


def test_page_three_two_selections_and_short_excerpt(page, monkeypatch):
    monkeypatch.setattr(book_view, "_load_units", Mock(side_effect=FileNotFoundError))
    page.chunks = [dict(p.A), dict(p.EXTRA)]
    text = p.A["text"] + "\n" + p.EXTRA["text"]
    graph = first(page, monkeypatch, text[14:26])
    assert graph["sources"][0]["window_breaks"] == [19]
    reject(page, graph, text[14:26], "discontinuous")
    for claim in graph["claims"]:
        for ref in claim["refs"]:
            assert ref["support"] is None
            assert "\n" not in ref.get("quote", "")
    picks = [dict(source_id="A_001", quote=t) for t in (text[:9], text[20:26])]
    for n, pair in enumerate((picks, picks[::-1])):
        page.plan.append(text_stream(p.REVIEW, "stop"))
        child = p.graph(page, page.client.post(p.POST, json=p.review(page, graph, selections=pair, rid=f"pair{n}")))
        assert [s["text"] for s in child["sources"]] == [q["quote"] for q in pair]
        assert [s["window_breaks"] for s in child["sources"]] == [[], []]
    forged = dict(picks[0], window_breaks=[])
    assert page.client.post(p.POST, json=p.review(page, graph, selections=[forged])).status_code == 422
    reject(page, graph, "不存在的内容", "ambiguous")


def test_repeated_page_keeps_version_even_when_display_and_breaks_match(page, monkeypatch):
    page.chunks = rows(monkeypatch, 0)
    old = page.chunks
    graph = first(page, monkeypatch, HEAD)
    raw = "\n\n".join((HEAD, *PAIRS[0]) * 2) + "\n\n尾部另有修订"
    page.chunks = []
    ingest_pdf._append_page(page.chunks, "A", 3, raw)
    assert [c["text"] for c in page.chunks[:3]] == [c["text"] for c in old[:3]]
    assert page.chunks[0]["page_origin"]["version"] != old[0]["page_origin"]["version"]
    reject(page, graph, HEAD, "stale")


def test_no_page_cannot_reassign_neighbor_on_replay(page, monkeypatch):
    monkeypatch.setattr(book_view, "_load_units", Mock(side_effect=FileNotFoundError))
    page.chunks = [dict(p.A), dict(p.EXTRA)]
    graph = first(page, monkeypatch, p.EXTRA["text"])
    page.chunks[1]["id"] = "A_903"
    reject(page, graph, p.EXTRA["text"], "stale")


def test_legacy_real_center_lf_survives_but_unknown_neighbor_join_does_not(page, monkeypatch):
    monkeypatch.setattr(book_view, "_load_units", Mock(side_effect=FileNotFoundError))
    center = "构件\n尺寸"
    page.chunks = [dict(p.A, text=center), dict(p.EXTRA, text=X), dict(p.EXTRA, id="A_003", text=Y)]
    graph = first(page, monkeypatch, center)
    source = session_store._sessions[page.sid][1]["meta"]["evidence_v1"]["sources"][0]
    source.pop("window_breaks")
    source.pop("fragment_proof")
    page.chunks[1]["text"] = X + "\n" + Y
    page.chunks = page.chunks[:2]
    reject(page, graph, X + "\n" + Y, "discontinuous")
    pc.review(page, graph, p.A["id"], center)
