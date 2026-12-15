"""Audit only the actions actually observable by the question routes."""

import json
from concurrent.futures import ThreadPoolExecutor

import pytest

from routers import chat, sessions
from tests import test_answer_evidence as proof
from tests import test_evidence_identity as evidence
from tests import test_late_session as tx
from tests import test_round_identity as identity

lab = proof.lab
desk = proof.desk
books = evidence.books
medium = tx.medium
SID = tx.SID
PRIVATE = "保密哨兵/路径/内部内容"
SEARCH = {"action": "search", "status": "requested"}
OPEN = {"action": "open", "status": "requested"}


def check(response, rows, steps, truncated=False):
    identity.reconcile(response, *rows[-2:])
    meta = rows[-1]["meta"]
    assert "actions_v1" not in rows[-2]["meta"]
    receipt = identity.payload(response, "receipt")
    assert "usage" not in receipt
    if not steps:
        assert "actions_v1" not in meta
        assert "actions_v1" not in receipt
        return
    expected = {"items": steps, "truncated": truncated}
    assert meta["actions_v1"] == receipt["actions_v1"] == expected
    assert PRIVATE not in json.dumps(rows, ensure_ascii=False)


@pytest.mark.parametrize("result", ["opened", "unavailable"])
def test_real_tool_results_and_ambiguous_passage(books, monkeypatch, result):
    books.chunks[1].update(id=evidence.CID, text=evidence.TARGET)
    if result == "unavailable":
        monkeypatch.setattr(proof.tutor_agent, "retrieve", lambda *a, **kw: books.chunks[:2])
    response, (_, opened) = evidence.tutor_round(books, evidence.SEARCH, evidence.OPEN)
    assert ("全书窗口" in opened) is (result == "opened")
    assert len(books.bodies) == 3
    assert "actions_v1" not in str(books.bodies)
    check(response, proof.history(books), [
        SEARCH, dict(action="search", status="returned"), OPEN, dict(action="open", status=result)
    ])
    assert len(books.bodies) == 3


def test_ask_review_and_next_prompt_have_separate_actions(desk):
    ask = proof.first(desk)
    graph = proof.graph(desk, ask)
    check(ask, proof.history(desk), [dict(action="search", status="returned")])
    desk.plan.append(proof.sdk.text_stream(proof.REVIEW, "stop"))
    reply = desk.client.post(proof.POST, json=proof.review(desk, graph))
    child = proof.graph(desk, reply)
    assert child["parent_turn_id"] == graph["turn_id"]
    check(reply, proof.history(desk), [dict(action="review", status="selected")])
    follow = proof.first(desk, rid="follow")
    check(follow, proof.history(desk), [dict(action="search", status="returned")])
    assert len(desk.bodies) == 3
    assert "actions_v1" not in str(desk.bodies)
    assert "question_id" not in str(desk.bodies)


def step(name="open_passage", kind="tool_call", label=PRIVATE):
    return dict(type="step", name=name, step_type=kind, label=label,
                args={"query": PRIVATE}, preview=PRIVATE, raw=PRIVATE)


def inject(m, monkeypatch, frames, *, fail=False):
    def stream(text, **kwargs):
        m.sent.append(text)
        yield from frames
        if fail:
            raise RuntimeError(PRIVATE)
        yield dict(type="token", text="合成回答")
        yield dict(type="end", answer="合成回答")

    m.seed(SID)
    monkeypatch.setattr(chat, "stream_tutor", stream)
    return tx.ask(m, "/tutor")


@pytest.mark.parametrize("fail", [True, False])
def test_requests_without_result_cannot_count_as_success(medium, monkeypatch, fail):
    m = medium
    response = inject(m, monkeypatch, [step(), step("search_book")], fail=fail)
    assert tx.terminal(response) == ("error" if fail else "ok")
    assert m.sent == ["慢问"]
    check(response, identity.history(m), [OPEN, SEARCH])
    assert PRIVATE not in response.text


def test_step_projection_never_exports_free_text_or_guesses_unknown_results(medium, monkeypatch):
    m = medium
    response = inject(m, monkeypatch, [
        step(PRIVATE), step("save_note"), step("open_passage", "tool_result"),
        step("search_book", "tool_result", "没有找到片段"), step(kind=PRIVATE),
    ])
    assert PRIVATE not in response.text
    assert "已保存笔记" not in response.text
    check(response, identity.history(m), [
        dict(action="open", status="unknown"), dict(action="search", status="empty"),
    ])


@pytest.mark.parametrize("count", [24, 25, 127])
def test_bounded_and_ordered(medium, monkeypatch, count):
    response = inject(medium, monkeypatch, [step() for _ in range(count)])
    assert PRIVATE not in response.text
    rows = identity.history(medium)
    check(response, rows, [OPEN] * 24, count > 24)
    assert len(json.dumps(rows[-1]["meta"]["actions_v1"]).encode()) < 1500


@pytest.mark.parametrize("source", ["empty", "missing", "table"])
def test_no_search_inferred_from_labels_or_sources(medium, monkeypatch, source):
    m = medium
    m.seed(SID)
    meta = {"empty": {"retrieved": []}, "missing": {}, "table": {"rewrite_method": "table"}}[source]
    hits = [] if source == "empty" else [proof.A]
    tokens = iter([(bool(hits), "", "结果")])
    monkeypatch.setattr(chat, "begin_ask", lambda *a, **kw: (hits, tokens, meta))
    response = tx.ask(m, "/ask")
    expected = [dict(action="search", status="empty")] if source == "empty" else []
    check(response, identity.history(m), expected)


def test_citations_are_not_a_search_record(medium, monkeypatch):
    m = medium
    m.seed(SID)
    m.reader.execute("INSERT INTO sessions(session_id,role,content) VALUES (?, 'assistant', ?)",
                     (SID, "旧答 [A_001 p.3]"))
    monkeypatch.setattr(sessions, "load_chunks", lambda: [proof.A])
    rows = identity.history(m)
    assert rows[-1]["meta"] == {"hits_source": "citations"}
    assert len(rows[-1]["hits"]) == 1
    assert not m.sent


@pytest.mark.parametrize("ending", ["stop", "after", "before", "concurrent"])
def test_snapshot_stays_with_its_own_write(medium, monkeypatch, ending):
    m = medium
    m.seed(SID)

    def stream(text, **kwargs):
        m.sent.append(text)
        if text == "慢问":
            yield step()
            m.started.set()
            assert m.release.wait(6)
        else:
            yield step("search_book")
        yield dict(type="token", text="同文")
        yield dict(type="end", answer="同文")

    monkeypatch.setattr(chat, "stream_tutor", stream)
    with ThreadPoolExecutor(1) as pool:
        future = pool.submit(tx.ask, m, "/tutor")
        try:
            assert m.started.wait(6)
            if ending == "stop":
                assert tx.stop(m).json()["status"] == "stopped"
            elif ending == "concurrent":
                later = tx.ask(m, "/tutor", rid="beta", text="后问")
            else:
                m.lose = ending
        finally:
            m.release.set()
        response = future.result()
    rows = identity.history(m)
    if ending == "concurrent":
        check(later, rows[2:4], [SEARCH])
        check(response, [rows[1], rows[4]], [OPEN])
        assert len(m.sent) == 2
    elif ending == "stop":
        check(response, rows, [OPEN])
    else:
        assert "event: receipt" not in response.text
        assert len(rows) == (3 if ending == "after" else 2)
        if ending == "after":
            assert rows[-1]["meta"]["actions_v1"]["items"] == [OPEN]
        assert len(m.sent) == 1


def test_live_projection_is_also_closed_to_private_fields(medium, monkeypatch):
    result = inject(medium, monkeypatch, [
        step(), step(kind="tool_result"), step("save_note"), step(PRIVATE), step(kind=PRIVATE),
    ])
    public = [json.loads(value) for event, value in proof.events(result) if event == "step"]
    assert public
    assert PRIVATE not in json.dumps(public, ensure_ascii=False)
    assert all(not item.get("args") for item in public)
    assert all(item["label"] for item in public)


def test_legacy_step_keeps_event_without_implying_execution(medium, monkeypatch):
    response = inject(medium, monkeypatch, [{"type": "step", "name": "search_book"}])
    legacy = identity.payload(response, "step")
    assert legacy["name"] == "search_book"
    assert legacy["type"] is None
    check(response, identity.history(medium), [])
