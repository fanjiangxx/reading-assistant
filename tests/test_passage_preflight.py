"""Read, publish and ask via the signed in-process service contract."""

from uuid import uuid4

import pytest
from test_publication_lifetime import Gate, assert_rejected, change
from test_service_chain import (
    VERSION,
    directory,
    graph,
    headers,
    history,
    intent,
    read,
    remove,
    review,
    sample,
    session,
    submit,
)
from test_service_chain import authenticated as authenticated
from test_service_chain import catalog as catalog
from test_service_chain import desk as desk
from test_service_chain import media as media
from test_service_chain import offline as offline
from test_service_chain import shared_thread as shared_thread

import metrics
import published_book

STALE = "X-FinRAG-Evidence-Error"
SWITCH = "X-FinRAG-Account-Changed"


@pytest.fixture
def selection(media):
    name = "bay.txt"
    body, phrase = sample(name, 1)
    submit(media.api, body, name)
    page = read(media.api, "text", name)
    assert phrase in page.json()["text"]
    return session(media.api, name), page.headers[VERSION], phrase


def ask(c, ref, version, quote, *, rid=None, problem="晨间观察记载了什么？", headers=None):
    fields = {VERSION: version} if version is not None else {}
    params = dict(**ref, problem=problem, rid=rid or uuid4().hex, passage=quote)
    return c.api.get("/ask", params=params, headers=headers if headers is not None else fields)


def negative(c, ref, get, status=409):
    rows, sent = history(c.api, ref), len(c.wire)
    before = metrics.snapshot()["llm"]["calls"]
    reply = get()
    after = history(c.api, ref)
    print("PREFLIGHT", reply.status_code, reply.headers.get(STALE), "packets", len(c.wire) - sent,
          "rows", len(after) - len(rows), "calls", metrics.snapshot()["llm"]["calls"] - before)
    assert reply.status_code == status
    assert reply.headers["content-type"] == "application/json"
    assert SWITCH not in reply.headers
    assert "event:" not in reply.text
    if status == 409:
        assert reply.headers[STALE] == "stale"
        assert set(reply.json()) == {"detail"}
        assert isinstance(reply.json()["detail"], str)
        print("FORM", reply.text)
    else:
        assert STALE not in reply.headers
    assert sent == len(c.wire)
    assert after == rows
    assert metrics.snapshot()["llm"]["calls"] == before


@pytest.mark.parametrize("kind", ["none", "old", "wrong", "new-text", "same-again", "deleted"])
def test_draft_cannot_claim_a_different_publication(media, selection, kind):
    ref, old, phrase = selection
    api, name = media.api, ref["doc_id"]
    data, current = sample(name, 2)
    if kind in {"same-again", "deleted"}:
        assert remove(api, {**intent(), VERSION: old}, name).status_code == 200
        if kind == "same-again":
            submit(api, sample(name, 1)[0], name)
            assert directory(api)[name] != old
    else:
        submit(api, data, name, old)
    version = None if kind == "none" else directory(api)[name] if kind == "wrong" else old
    negative(media, ref, lambda: ask(media, ref, version, current if kind == "new-text" else phrase))


@pytest.mark.parametrize("kind", ["no-book", "absent", "bad", "double", "case", "gapped", "side", "side-text"])
def test_require_main_book_and_exact_contiguous_input(media, selection, kind):
    ref, version, phrase = selection
    args, headers = ref, None
    if kind == "no-book":
        args = dict(ref, doc_id="")
    elif kind == "absent":
        version = None
    elif kind == "bad":
        version = "invalid"
    elif kind == "double":
        headers = [(VERSION, version)] * 2
    elif kind == "case":
        version = version.upper()
    elif kind == "gapped":
        phrase = phrase[0] + phrase[2:]
    else:
        side = "inlet.txt"
        data, marker = sample(side, 2)
        submit(media.api, data, side)
        args = dict(ref, doc_ids=side + "," + ref["doc_id"])
        if kind == "side":
            version = directory(media.api)[side]
        else:
            phrase = marker
    negative(media, ref, lambda: ask(media, args, version, phrase, headers=headers))


@pytest.mark.parametrize("kind", ["denied", "outage", "partial", "unbound"])
def test_reject_without_mislabeling(media, selection, kind, monkeypatch):
    ref, version, phrase = selection
    if kind == "denied":
        media.deny.add((7, "books"))
    elif kind == "partial":
        media.fail = dict(doc_id=ref["doc_id"], part="text", version=version,
                          data=dict(text=phrase, char_count=len(phrase) + 1))
    elif kind == "unbound":
        from publication_port import NotSent
        from routers import library

        def unavailable(request):
            raise NotSent

        monkeypatch.setattr(library, "_catalog", unavailable)
    else:
        media.fail = "before"
    negative(media, ref, lambda: ask(media, ref, version, phrase), 403 if kind == "denied" else 503)


@pytest.mark.parametrize("mode", ["update", "revoke"])
def test_change_after_catalog_return(media, selection, mode, monkeypatch):
    ref, version, phrase = selection
    gate = Gate()
    original = published_book.checked

    def after_read(choice, result):
        obj = original(choice, result)
        if choice.part == "text":
            gate.pause()
        return obj

    monkeypatch.setattr(published_book, "checked", after_read)
    negative(media, ref, lambda: gate.run(lambda: ask(media, ref, version, phrase),
                                         lambda: change(media, ref, version, mode)), 403 if mode == "revoke" else 409)


def test_reselect_same_id_review_and_free_question(media, selection):
    ref, version, phrase = selection
    rid = uuid4().hex
    negative(media, ref, lambda: ask(media, ref, version, phrase + "缺", rid=rid))
    before = len(media.calls)
    markers = graph(media.api, ref, ask(media, ref, version, "  " + phrase + " \n", rid=rid))
    readings = [r["reading"] for r in media.calls[before:] if r.get("reading")]
    assert [r["part"] for r in readings][:2] == ["text", "stamp"]
    assert sum(r["part"] == "inventory" for r in readings) == 1
    assert all(r["doc_id"] == ref["doc_id"] for r in readings)
    assert markers["publication_versions"] == {ref["doc_id"]: version}
    assert "用户框选段落：\n" + phrase + "\n\n" in media.outgoing[0]
    graph(media.api, ref, review(media.api, ref, markers, phrase))
    assert len(media.wire) == 2
    assert len(history(media.api, ref)) == 4
    submit(media.api, sample(ref["doc_id"], 2)[0], ref["doc_id"], version)
    negative(media, ref, lambda: review(media.api, ref, markers, phrase))
    fresh = session(media.api, ref["doc_id"])
    sent = len(media.calls)
    graph(media.api, fresh, ask(media, fresh, None, "  ", problem=phrase))
    assert len(media.wire) == 3
    assert len(history(media.api, fresh)) == 2
    assert "用户框选段落" not in media.outgoing[-1]
    assert not any((r.get("reading") or {}).get("part") == "text" for r in media.calls[sent:])


@pytest.mark.parametrize("prefix", [798, 799])
def test_utf16_boundary_and_duplicate(media, prefix):
    name = "delta.txt"
    start = "晨间观察" + "河" * (prefix - 4)
    phrase = start + "🦆" + "e\u0301"
    submit(media.api, (phrase + "\n" + phrase).encode(), name)
    version = directory(media.api)[name]
    ref = session(media.api, name)
    quote = phrase[:prefix + (prefix == 798)]
    assert len(quote.encode("utf-16-le")) // 2 == (800 if prefix == 798 else 799)
    negative(media, ref, lambda: ask(media, ref, version, start + "\ufffd"))
    negative(media, ref, lambda: ask(media, ref, version, start + "🦆é"))
    graph(media.api, ref, ask(media, ref, version, quote))
    assert "用户框选段落：\n" + quote + "\n\n" in media.outgoing[0]
    assert len(media.wire) == 1


def test_multiple_documents_with_a_real_primary(media, selection):
    ref, version, phrase = selection
    other = "east.txt"
    submit(media.api, sample(other, 2)[0], other)
    peer = directory(media.api)[other]
    submit(media.api, sample(other, 3)[0], other, peer)
    args = dict(ref, doc_ids=other + "," + ref["doc_id"])
    graph(media.api, ref, ask(media, args, version, phrase))
    assert len(media.wire) == 1
    assert len(history(media.api, ref)) == 2


@pytest.mark.parametrize("point", ["send", "retry", "response", "save"])
def test_handoffs_still_recheck(media, selection, monkeypatch, point):
    ref, version, phrase = selection
    gate = Gate()
    gate.install(monkeypatch, point)
    response = gate.run(lambda: ask(media, ref, version, phrase),
                        lambda: change(media, ref, version, "update"))
    assert_rejected(media, ref, response, gate.packets, int(point != "send"))

def test_account_and_session_errors_precede_selection(media, selection):
    ref, version, phrase = selection
    response = ask(media, ref, version, phrase, headers={"X-FinRAG-Account": "different"})
    assert response.status_code == 409
    assert response.headers[SWITCH] == "1"
    assert STALE not in response.headers
    foreign = {**headers(8), VERSION: version}
    negative(media, ref, lambda: ask(media, ref, version, phrase, headers=foreign), 404)
    assert not media.wire
    assert not history(media.api, ref)


def test_switch_on_first_inventory(media, selection, monkeypatch):
    from dataclasses import replace

    from routers import library

    ref, version, phrase = selection
    original, gate = library._catalog, Gate()

    def bind(request):
        port, uid = original(request)

        def listing(subject, **kw):
            if getattr(kw.get("reading"), "part", "") == "inventory":
                gate.pause()
            return port.books(subject, **kw)

        return replace(port, books=listing), uid

    monkeypatch.setattr(library, "_catalog", bind)
    negative(media, ref, lambda: gate.run(lambda: ask(media, ref, version, phrase),
                                         lambda: change(media, ref, version, "update")))


def test_followup_with_selection_keeps_rewrite_separate(media, selection, monkeypatch):
    import json

    import httpx

    ref, version, phrase = selection
    monkeypatch.setenv("FINRAG_QUERY_REWRITE", "1")
    packets = []
    send = httpx.MockTransport.handle_request

    def observe(transport, request):
        if request.url.host == "model.invalid":
            packets.append(json.loads(request.content))
        return send(transport, request)

    monkeypatch.setattr(httpx.MockTransport, "handle_request", observe)
    graph(media.api, ref, ask(media, ref, None, ""))
    graph(media.api, ref, ask(media, ref, version, phrase, problem="还有呢？"))
    assert [p["stream"] for p in packets] == [True, False, True]
    assert "用户框选段落" not in str(packets[1])
    assert phrase not in str(packets[1])
    user = packets[-1]["messages"][-1]["content"]
    assert "问题：还有呢？" in user
    assert "用户框选段落：\n" + phrase in user
    assert len(history(media.api, ref)) == 4
    assert metrics.snapshot()["llm"]["calls"] == 3


def test_question_snapshot_uses_selected_occurrence(media):
    doc, quote = "river.txt", "九月一日起移至南岸"
    submit(media.api, ("甲🦆" + quote + "\n乙" + quote).encode(), doc)
    original = read(media.api, "text", doc)
    version = original.headers[VERSION]
    ref = session(media.api, doc)
    pos = original.json()["text"].rindex(quote)
    for wrong in (pos - 1, -1, "x"):
        negative(media, ref, lambda wrong=wrong: ask(media, {**ref, "passage_start": wrong}, version, quote))
    graph(media.api, ref, ask(media, {**ref, "passage_start": pos}, version, quote))
    question = history(media.api, ref)[-2]
    assert question["meta"]["passage_v1"] == dict(doc=doc, quote=quote, version=version, start=pos)
    assert question["content"] == "晨间观察记载了什么？"
