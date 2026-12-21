"""Trace the same source from search through SDK input, history, review and practice."""

import json

import pytest
from fastapi import HTTPException

import book_view
import pipeline
import practice_sources
import tutor_agent
from tests import test_answer_evidence as proof

lab = proof.lab
desk = proof.desk
sdk = proof.sdk
CID = proof.A["id"]
TAG = f"[{CID} p.3]"
QUERY = "TARG2"
TARGET = f"{QUERY}。乙实付73万元。"


@pytest.fixture
def books(desk, monkeypatch):
    monkeypatch.setattr(book_view, "load_chunks", lambda: desk.chunks)
    monkeypatch.setattr(book_view, "_load_units", lambda doc: [
        (row["page"], row["text"]) for row in desk.chunks if row["doc_id"] == doc
    ])
    monkeypatch.setattr(book_view, "chunk_settings", lambda: ("fixed", 500, 0))
    monkeypatch.setattr(book_view, "_split_spans", lambda text, *_: [(0, len(text), text)])
    return desk


def tutor_round(books, *actions, answer="乙实付73万元。", scopes="A,B"):
    for i, (name, args) in enumerate(actions, 1):
        frames = sdk.tool_stream()
        call = frames[1]["choices"][0]["delta"]["tool_calls"][0]
        call.update(id=f"c{i}", function=dict(name=name, arguments=json.dumps(args)))
        books.plan.append(frames)
    books.plan.append(sdk.text_stream(answer + TAG, "stop"))
    response = books.client.get("/tutor", params=dict(
        problem=QUERY, doc_id=scopes.split(",")[0], doc_ids=scopes, session_id=books.sid, rid="round",
    ))
    assert proof.events(response)[-1] == ("done", "ok")
    sdk.check_usage(books, len(actions) + 1)
    messages = [m for m in books.bodies[-1]["messages"] if m["role"] == "tool"]
    assert [m["tool_call_id"] for m in messages] == [f"c{i + 1}" for i in range(len(actions))]
    return response, [m["content"] for m in messages]


SEARCH = ("search_book", dict(query=QUERY))
OPEN = ("open_passage", dict(chunk_id=CID))


def ambiguous(desk, response):
    graph = proof.graph(desk, response)
    assert "cite_warning" in dict(proof.events(response))
    meta = proof.history(desk)[-1]["meta"]
    assert not meta["cite_ok"]
    claim, = graph["claims"]
    assert not claim["refs"]
    assert claim["unresolved"] == [TAG]
    assert not any(source["cited"] for source in graph["sources"])
    return graph


def selection(desk, graph, source_id, quote):
    return proof.review(desk, graph, selections=[dict(source_id=source_id, quote=quote)])


def test_unique_search_opens_its_book_even_with_cross_book_collision(books):
    books.chunks[1].update(id=CID, text=TARGET)
    response, (search, opened) = tutor_round(books, SEARCH, OPEN)
    assert search == books.bodies[1]["messages"][-1]["content"]
    assert TARGET in search
    assert "doc=A" not in search
    assert "doc=B page=3" in opened
    assert TAG not in opened
    assert TARGET in opened
    assert proof.A["text"] not in opened
    assert proof.A["text"] not in str(books.bodies)
    graph = ambiguous(books, response)
    source, = graph["sources"]
    assert source["id"] != CID
    assert source["chunk_id"] == CID
    assert source["doc_id"] == "B"
    assert source["origin"] == "open_passage"
    assert source["retrieved"]
    quote = "乙实付73万元"
    body = selection(books, graph, CID, quote)
    assert books.client.post(proof.POST, json=body).status_code == 409
    sid = source["id"]
    body = selection(books, graph, sid, quote)
    passage = practice_sources.resolve(1, dict(sid=books.sid, turn_id=graph["turn_id"], **body["selections"][0]))
    assert passage.text == quote
    assert passage.locator["doc_id"] == "B"
    books.plan.append(sdk.text_stream(f"{quote}。[{sid} p.3]", "stop"))
    reviewed = proof.graph(books, books.client.post(proof.POST, json=body))
    chosen, = reviewed["sources"]
    assert chosen["id"] == sid
    assert chosen["chunk_id"] == CID
    assert chosen["cited"]
    assert chosen["text"] == quote
    assert chosen["doc_id"] == "B"
    assert proof.A["text"] not in str(books.bodies[-1])
    sdk.check_usage(books, 4)


@pytest.mark.parametrize("actions", [(SEARCH, OPEN), (OPEN, SEARCH), (SEARCH, OPEN, SEARCH)])
def test_short_retrieved_text_retains_opened_range_not_neighbor_authority(books, actions):
    books.chunks[0]["text"] = TARGET
    response, messages = tutor_round(books, *actions)
    full = TARGET + "\n\n" + proof.EXTRA["text"]
    assert messages[actions.index(OPEN)].endswith(full)
    graph = proof.graph(books, response)
    source, = graph["sources"]
    assert source["origin"] == "open_passage"
    assert source["context_range"] == [0, len(full)]
    assert source["retrieved"]
    assert source["cited"]
    assert source["text"] == TARGET
    ref, = graph["claims"][0]["refs"]
    assert ref["quote"] == TARGET[ref["start"]:ref["end"]] == "乙实付73万元"
    body = selection(books, graph, CID, proof.EXTRA["text"])
    assert books.client.post(proof.POST, json=body).status_code == 409
    books.plan.append(sdk.text_stream("有待核实。", "stop"))
    proof.graph(books, books.client.post(proof.POST, json=body | dict(selections=[])))
    messages = books.bodies[-1]["messages"]
    assert [m["role"] for m in messages] == ["system", "user", "assistant", "user"]
    prompt = messages[1]["content"]
    assert TARGET in prompt
    assert proof.EXTRA["text"] not in prompt
    assert proof.EXTRA["text"] not in str(messages)


@pytest.mark.parametrize("searched", [False, True])
def test_unresolved_collision_never_opens_first_or_last_book(books, monkeypatch, searched):
    books.chunks[1].update(id=CID, text=TARGET)
    if searched:
        monkeypatch.setattr(tutor_agent, "retrieve", lambda *a, **kw: books.chunks[:2])
    attempts = []
    monkeypatch.setattr(tutor_agent, "book_locate", lambda *args: attempts.append(args) or book_view.book_locate(*args))
    response, messages = tutor_round(books, *((SEARCH, OPEN) if searched else (OPEN,)))
    assert not attempts
    assert "未打开" in messages[-1]
    assert "全书窗口" not in messages[-1]
    steps = [json.loads(data) for kind, data in proof.events(response) if kind == "step"]
    assert steps[-1]["type"] == "tool_result"
    assert "未打开" in steps[-1]["label"]
    if searched:
        assert len(ambiguous(books, response)["sources"]) == 2
    else:
        assert "evidence" not in dict(proof.events(response))


def test_direct_open_unambiguous_inside_selected_book(books):
    books.chunks[1].update(id=CID, text=TARGET)
    response, (opened,) = tutor_round(books, OPEN, scopes="B")
    assert TARGET in opened
    assert "doc=B" in opened
    assert proof.A["text"] not in opened
    source, = proof.graph(books, response)["sources"]
    assert not source["retrieved"]
    assert source["cited"]
    assert source["doc_id"] == "B"


@pytest.mark.parametrize("change", ["doc_id", "page", "text", "offset"])
def test_stale_search_or_wrong_offset_cannot_send_another_window(books, monkeypatch, change):
    books.chunks[0]["text"] = TARGET
    if change == "offset":
        monkeypatch.setattr(tutor_agent, "book_locate", lambda *_: dict(page=3, start=1, end=len(TARGET)))
    else:
        old = dict(books.chunks[0])
        books.chunks[0][change] = {"doc_id": "B", "page": 5, "text": "换版正文"}[change]
        monkeypatch.setattr(tutor_agent, "retrieve", lambda *a, **kw: [old])
    response, (_, opened) = tutor_round(books, SEARCH, OPEN)
    assert "全书窗口" not in opened
    assert "换版正文" not in opened
    assert proof.EXTRA["text"] not in opened
    assert all("context_range" not in s for s in proof.graph(books, response)["sources"])


@pytest.mark.parametrize("expand", ["0", "1"])
def test_conflicting_text_at_same_location_cannot_produce_a_quote(desk, monkeypatch, expand):
    monkeypatch.setenv("FINRAG_PAGE_EXPAND", expand)
    desk.chunks.insert(1, dict(proof.A, text="本期金额更正为92元。"))
    response = proof.first(desk, "本期金额为12元。" + TAG)
    graph = ambiguous(desk, response)
    pair = [s for s in graph["sources"] if s["chunk_id"] == CID]
    assert len({s["id"] for s in pair}) == 2
    assert {s["text"] for s in pair} == {row["text"] for row in desk.chunks[:2]}
    assert len({s["chunk_version"] for s in pair}) == 2
    prompt = desk.bodies[0]["messages"][-1]["content"]
    assert all(f"{TAG} {row['text']}" in prompt for row in desk.chunks[:2])
    for sid in (CID, *(s["id"] for s in pair)):
        body = selection(desk, graph, sid, "本期金额为12元")
        assert desk.client.post(proof.POST, json=body).status_code == 409
        with pytest.raises(HTTPException) as denied:
            practice_sources.resolve(1, dict(sid=desk.sid, turn_id=graph["turn_id"], **body["selections"][0]))
        assert denied.value.status_code == 409
    sdk.check_usage(desk, 1)


def test_one_ranked_hit_cannot_hide_current_same_page_conflict(desk, monkeypatch):
    desk.chunks.insert(1, dict(proof.A, text="本期金额更正为92元。"))
    monkeypatch.setattr(pipeline, "retrieve", lambda *a, **kw: [desk.chunks[0]])
    response = proof.first(desk, "本期金额为12元。" + TAG)
    prompt = desk.bodies[0]["messages"][-1]["content"]
    assert f"{TAG} {proof.A['text']}" in prompt
    assert "更正" not in prompt
    assert "92元" not in prompt
    ambiguous(desk, response)


def test_same_record_retrieved_twice_keeps_one_verifiable_source(desk, monkeypatch):
    monkeypatch.setattr(pipeline, "retrieve", lambda *a, **kw: [proof.A, dict(proof.A, score=1)])
    response = proof.first(desk, "本期金额为12元。" + TAG)
    data = proof.graph(desk, response)
    assert "cite_warning" not in dict(proof.events(response))
    assert proof.history(desk)[-1]["meta"]["cite_ok"]
    sent, = json.loads(dict(proof.events(response))["sources"])
    assert sent == dict(proof.A, text=proof.A["text"] + "\n" + proof.EXTRA["text"])
    assert proof.history(desk)[-1]["hits"] == [dict(sent, expanded=True)]
    assert desk.bodies[0]["messages"][-1]["content"].count(proof.A["text"]) == 1
    source, = data["sources"]
    assert source["id"] == CID
    assert source["cited"]
    assert data["claims"][0]["refs"][0]["quote"] == "本期金额为12元"


def test_tutor_does_not_open_same_book_conflicting_versions_with_one_ranked(books, monkeypatch):
    books.chunks.insert(1, dict(proof.A, text="本期金额更正为92元。"))
    monkeypatch.setattr(tutor_agent, "retrieve", lambda *a, **kw: books.chunks[:1])
    response, (search, opened) = tutor_round(books, SEARCH, OPEN, answer="本期金额为12元。")
    assert "更正" not in search
    assert "全书窗口" not in opened
    assert "更正" not in str(books.bodies)
    ambiguous(books, response)


def test_old_index_with_multiple_possible_offsets_does_not_guess(books):
    books.chunks[0].update(id="old", text=TARGET)
    books.chunks[-1]["text"] = TARGET
    response, (opened,) = tutor_round(books, ("open_passage", dict(chunk_id="old")))
    assert "全书窗口" not in opened
    assert "evidence" not in dict(proof.events(response))


def test_previous_page_same_number_is_a_distinct_source(desk, monkeypatch):
    desk.chunks.insert(1, dict(proof.A, page=2, text="另一页说明。"))
    monkeypatch.setattr(pipeline, "retrieve", lambda *a, **kw: desk.chunks[:1])
    response = proof.first(desk, "本期金额为12元。" + TAG)
    assert "另一页说明" in str(desk.bodies[0])
    data = ambiguous(desk, response)
    assert {s["page"] for s in data["sources"]} == {2, 3}


def test_other_book_outside_search_does_not_invalidate_unique_ask_hit(desk, monkeypatch):
    desk.chunks[1].update(id=CID, text=TARGET)
    monkeypatch.setattr(pipeline, "retrieve", lambda *a, **kw: desk.chunks[:1])
    desk.plan.append(sdk.text_stream("本期金额为12元。" + TAG, "stop"))
    params = dict(problem=QUERY, doc_id="A", session_id=desk.sid, rid="scope")
    response = desk.client.get("/ask", params=params)
    data = proof.graph(desk, response)
    assert "cite_warning" not in dict(proof.events(response))
    source, = data["sources"]
    assert source["cited"]
    assert source["doc_id"] == "A"
    assert TARGET not in str(desk.bodies)


@pytest.mark.parametrize("moved", [False, True])
def test_old_index_never_takes_another_page_for_matching_words(books, monkeypatch, moved):
    books.chunks[0].update(id="old", text=TARGET)
    prefix = TARGET + ("旁注" * 180)
    units = [(2, prefix), (3, "更换正文" if moved else TARGET)]
    monkeypatch.setattr(book_view, "_load_units", lambda _: units)
    response, (opened,) = tutor_round(books, ("open_passage", dict(chunk_id="old")))
    if moved:
        assert "全书窗口" not in opened
        assert "evidence" not in dict(proof.events(response))
    else:
        start = len(prefix) + 2
        assert f"page=3 offset={start}-{start + len(TARGET)}" in opened
        source, = proof.graph(books, response)["sources"]
        assert source["context_range"][0] == start - 280


def test_out_of_scope_candidate_cannot_reach_tool_or_web_history(books, monkeypatch):
    books.chunks[1].update(id=CID, text=TARGET)
    monkeypatch.setattr(tutor_agent, "retrieve", lambda *a, **kw: books.chunks[:2])
    response, (search, opened) = tutor_round(books, SEARCH, OPEN, scopes="B")
    assert TARGET in search
    assert TARGET in opened
    assert proof.A["text"] not in str(books.bodies)
    sent, = json.loads(dict(proof.events(response))["sources"])
    assert sent["doc_id"] == "B"
    assert [sent] == proof.history(books)[-1]["hits"]
    source, = proof.graph(books, response)["sources"]
    assert source["cited"]
    assert source["doc_id"] == "B"
