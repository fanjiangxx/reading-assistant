"""Owned sessions through the real SDK, graph, HTTP streaming and history APIs."""

import asyncio
import json
from secrets import token_hex

import pytest

import auth
import expand_hits
import model_settings
import pipeline
import retrieve
import session_store
import store
import stream_lifecycle as life
import tutor_agent
from routers import security, sessions
from tests import test_output_limit as sdk

lab = sdk.lab
A = dict(id="A_001", doc_id="A", page=3, text="本期金额为12元。另有补充。另有补充。")
B = dict(id="B_001", doc_id="B", page=3, text="本期金额为21元。范围不同。")
PREV = dict(id="B_000", doc_id="B", page=2, text="前页口径")
EXTRA = dict(id="A_002", doc_id="A", page=3, text="含其他费用。")
ANSWER = "合计33元 [A_001 p.3] [B_001 p.3]。本期金额为12元。[A_001 p.3]\n另有补充 [A_001 p.3]。"
REVIEW = "两份口径不同，需修正 [A_001 p.3] [B_001 p.3]。"
POST = "/ask/evidence"


def login(client, uid):
    client.cookies.set(auth.COOKIE_NAME, auth.create_access_token(dict(id=uid, username=f"user{uid}")))
    client.headers["X-FinRAG-Account"] = f"user{uid}"


@pytest.fixture
def desk(lab, monkeypatch):
    monkeypatch.setenv("FINRAG_JWT_SECRET", token_hex(32))
    monkeypatch.setattr(auth, "_fetch_user", lambda _, uid: dict(id=uid, username=f"user{uid}"))
    lab.chunks = [dict(row) for row in (A, B, PREV, EXTRA)]
    for module in (store, expand_hits, retrieve, tutor_agent, sessions):
        monkeypatch.setattr(module, "load_chunks", lambda: lab.chunks)
    monkeypatch.setattr(pipeline, "retrieve", lambda *a, **kw: lab.chunks[:2])
    lab.client.app.dependency_overrides.clear()
    lab.client.app.add_exception_handler(security.AuthenticationRequired, security.unauthenticated_response)
    login(lab.client, 1)
    lab.sid = lab.client.post("/sessions/new", params={"doc_id": "A"}).json()["session_id"]
    return lab


def history(desk):
    response = desk.client.get("/sessions/messages", params={"session_id": desk.sid})
    assert response.status_code == 200
    return response.json()["messages"]


def events(response):
    assert response.status_code == 200, response.text
    return [(part.splitlines()[0][7:], part.split("data: ", 1)[1])
            for part in response.text.strip().split("\n\n") if part.startswith("event: ")]


def graph(desk, response):
    stream = events(response)
    assert stream[-1] == ("done", "ok")
    assert [k for k, _ in stream][-2] == "evidence"
    result, = [json.loads(data) for k, data in stream if k == "evidence"]
    assert result["version"] == 1
    assert result["turn_id"]
    assert result == history(desk)[-1]["meta"]["evidence_v1"]
    return result


def first(desk, answer=ANSWER, route="/ask", reason="stop", rid="start"):
    frames = sdk.text_stream(answer, reason)
    frames.insert(1, sdk.frame({"reasoning_content": "隐藏内容 [B_000 p.2]"}))
    desk.plan.append(frames)
    params = dict(problem=sdk.QUESTION, doc_id="A", doc_ids="A,B", session_id=desk.sid, rid=rid)
    return desk.client.get(route, params=params)


def review(desk, original, **overrides):
    return dict(sid=desk.sid, turn_id=original["turn_id"], question="两份口径冲突，能相加吗？",
                selections=[dict(source_id="A_001", quote="金额为12元"),
                            dict(source_id="B_001", quote="金额为21元")], rid="review") | overrides


def test_claim_to_many_sources_and_retrieval_vs_prompt(desk):
    response = first(desk)
    data = graph(desk, response)
    assert "隐藏内容" not in response.text
    sources = {s["id"]: s for s in data["sources"]}
    assert set(sources) == {"A_001", "B_001", "B_000"}
    assert sources["A_001"]["text"] == A["text"] + "\n" + EXTRA["text"]
    assert sources["A_001"]["retrieved_text"] == A["text"]
    assert sources["B_000"]["retrieved"] is False
    assert not sources["B_000"]["cited"]
    for s in sources.values():
        assert s["title"]
        assert s["provided"]
        assert s["text"] in desk.bodies[0]["messages"][-1]["content"]
        assert s["page"] == (2 if s["id"] == "B_000" else 3)
    one, two, three = data["claims"]
    assert [ref["source_id"] for ref in one["refs"]] == ["A_001", "B_001"]
    exact, = two["refs"]
    assert exact["quote"] == "本期金额为12元"
    assert exact["support"] is None
    assert exact["quote"] == sources["A_001"]["text"][exact["start"]:exact["end"]]
    assert three["refs"][0]["source_id"] == "A_001"
    assert not three["refs"][0].get("quote")
    assert history(desk)[-1]["content"] == ANSWER
    sdk.check_usage(desk, 1)


def test_bad_labels_and_ambiguous_suffix_are_not_bindings(desk):
    result = graph(desk, first(desk, "陈述 [001 p.3] [B_001 p.4] [Z_001 p.3] [A_001 p.3]。"))
    claim, = result["claims"]
    assert [ref["source_id"] for ref in claim["refs"]] == ["A_001"]
    assert len(claim["unresolved"]) == 3
    assert not history(desk)[-1]["meta"]["cite_ok"]


def test_tutor_graph_tracks_real_clipped_tool_input_and_can_be_questioned(desk):
    desk.chunks.append(dict(id="B_002", doc_id="B", page=4, text="其他章节"))
    desk.chunks[0]["text"] = "  本期金额为12元。\n" + "字" * 390 + "尾部秘密"
    desk.plan.append(sdk.tool_stream())
    response = first(desk, "本期金额为12元 [A_001 p.3]。", "/tutor")
    assert "id=A_001" in desk.bodies[1]["messages"][-1]["content"]
    result = graph(desk, response)
    source = next(s for s in result["sources"] if s["id"] == "A_001")
    assert source["retrieved"]
    assert source["provided"]
    assert source["cited"]
    assert source["text"] == desk.chunks[0]["text"].strip()[:360]
    assert source["text"].replace("\n", " ") in desk.bodies[1]["messages"][-1]["content"]
    assert source["start"] == 2
    assert source["end"] == 362
    assert source["clipped"]
    body = review(desk, result, selections=[dict(source_id=source["id"], quote="尾部秘密")])
    assert desk.client.post(POST, json=body).status_code == 409
    body["selections"][0]["quote"] = "本期金额为12元"
    desk.plan.append(sdk.text_stream("保留 [A_001 p.3]。", "stop"))
    graph(desk, desk.client.post(POST, json=body))
    assert "尾部秘密" not in str(desk.bodies[-1])
    assert desk.actions == ["search_book"]
    sdk.check_usage(desk, 3)


def test_multiturn_review_only_selected_material_and_original(desk):
    original = graph(desk, first(desk))
    body = review(desk, original)
    desk.plan.append(sdk.text_stream(REVIEW, "stop"))
    revised = graph(desk, desk.client.post(POST, json=body))
    assert revised["parent_turn_id"] == original["turn_id"] != revised["turn_id"]
    assert revised["selections"] == body["selections"]
    assert [s["text"] for s in revised["sources"]] == [s["quote"] for s in body["selections"]]
    assert all(s["provided"] and not s["retrieved"] for s in revised["sources"])
    prompt = str(desk.bodies[-1]["messages"])
    assert all(part in prompt for part in ("金额为12元", "金额为21元", "修正", "证据不足", body["question"]))
    assert "前页口径" not in prompt
    assert EXTRA["text"] not in prompt
    assert "tools" not in desk.bodies[-1]
    assert events(desk.client.post(POST, json=body)) == [("done", "duplicate")]
    desk.plan.append(sdk.text_stream("仍缺少范围。", "stop"))
    again = review(desk, revised, selections=[], rid="again", question="还缺什么？")
    final = graph(desk, desk.client.post(POST, json=again))
    assert final["parent_turn_id"] == revised["turn_id"]
    messages = desk.bodies[-1]["messages"]
    assert messages[-2] == {"role": "assistant", "content": REVIEW}
    assert messages[-1] == {"role": "user", "content": again["question"]}
    rows = history(desk)
    assert [m["content"] for m in rows] == [
        sdk.QUESTION, ANSWER, body["question"], REVIEW, again["question"], "仍缺少范围。",
    ]
    assert rows[1]["meta"]["evidence_v1"] == original
    assert desk.records == ["ok"] * 3
    sdk.check_usage(desk, 3)


def test_untrusted_selections_stale_or_unowned_history_never_reach_model(desk):
    original = graph(desk, first(desk))
    body = review(desk, original)
    for extra, code in [
        (dict(turn_id="other"), 404), (dict(sid="legacy"), 404),
        (dict(question="   "), 422), (dict(doc_ids="C"), 422),
        (dict(selections=[dict(source_id="unknown", quote="伪造")]), 409),
        (dict(selections=[dict(source_id="A_001", quote="另有补充")]), 409),
        (dict(selections=[dict(source_id="A_001", quote="金额为21元")]), 409),
        (dict(selections=[dict(source_id="A_001", quote=A["text"], text="额外")]), 422),
    ]:
        assert desk.client.post(POST, json=body | extra).status_code == code
    login(desk.client, 2)
    assert desk.client.post(POST, json=body, headers={"X-FinRAG-Account": "user1"}).status_code == 409
    assert desk.client.post(POST, json=body).status_code == 404
    login(desk.client, 1)
    desk.chunks[-1]["text"] = "邻段已换"
    assert desk.client.post(POST, json=body).status_code == 409
    desk.chunks[-1] = EXTRA
    desk.chunks.pop(1)
    assert desk.client.post(POST, json=body).status_code == 409
    assert len(history(desk)) == 2
    sdk.check_usage(desk, 1)


def test_rate_limit_stop_and_truncation_never_publish_completed_graph(desk, monkeypatch):
    original = graph(desk, first(desk))
    body = review(desk, original)
    monkeypatch.setattr(life.rate_limit, "check", lambda _: (False, {"retry_after": 1}))
    assert events(desk.client.post(POST, json=body))[-1] == ("done", "rate_limited")
    assert len(history(desk)) == 2
    monkeypatch.setattr(life.rate_limit, "check", lambda _: (True, {}))
    desk.plan.append(sdk.text_stream(REVIEW, "length"))
    response = desk.client.post(POST, json=body)
    assert events(response)[-1] == ("done", "error")
    assert "event: evidence" not in response.text
    assert history(desk)[-1]["meta"]["interrupted"]
    assert "evidence_v1" not in history(desk)[-1]["meta"]
    assert desk.records == ["ok", "error"]
    sdk.check_usage(desk, 2)

    original_send = sdk.httpx.HTTPTransport.handle_request

    def stop(transport, request):
        params = dict(session_id=desk.sid, rid="stop")
        assert desk.client.post("/sessions/stop", params=params).json()["status"] == "stopped"
        return original_send(transport, request)

    monkeypatch.setattr(sdk.httpx.HTTPTransport, "handle_request", stop)
    desk.plan.append(sdk.text_stream(REVIEW, "stop"))
    response = desk.client.post(POST, json=body | {"rid": "stop"})
    assert events(response)[-1] == ("done", "stopped")
    assert "event: evidence" not in response.text
    assert history(desk)[-1]["meta"]["stopped"]
    assert desk.records[-1] == "aborted"
    assert not life._LIVE


def test_legacy_missing_hit_cannot_invent_a_binding(desk):
    session_store.append(desk.sid, "assistant", "旧标签 [Z_001 p.3] [A_001 p.9]")
    message, = history(desk)
    assert not message["hits"]
    assert "evidence_v1" not in message["meta"]


def test_overlapping_labels_and_different_books_keep_both_without_guessing(desk):
    desk.chunks[1]["id"] = A["id"]
    graph_data = graph(desk, first(desk, "同名编号 [A_001 p.3]。"))
    pair = [s for s in graph_data["sources"] if s["chunk_id"] == A["id"]]
    assert len({s["id"] for s in pair}) == 2
    assert {s["doc_id"] for s in pair} == {"A", "B"}
    assert not graph_data["claims"][0]["refs"]
    assert not history(desk)[-1]["meta"]["cite_ok"]


def test_reject_cross_origin_or_stale_cached_only_turn(desk, monkeypatch):
    data = graph(desk, first(desk))
    body = review(desk, data)
    for header in ({"Origin": "https://elsewhere.invalid"}, {"Sec-Fetch-Site": "cross-site"}):
        assert desk.client.post(POST, json=body, headers=header).status_code == 403
    for override in ({"sid": "legacy"}, {"sid": "s2-2-other"}):
        session_store._sessions[override["sid"]] = history(desk)
        assert desk.client.post(POST, json=body | override).status_code == 404
    cached = history(desk)
    monkeypatch.setattr(session_store.cache, "get_json", lambda _: cached)
    monkeypatch.setattr(session_store, "_sessions", {})
    assert desk.client.post(POST, json=body).status_code == 404
    sdk.check_usage(desk, 1)


def test_review_uses_account_connection_and_no_unselected_history(desk, monkeypatch):
    original = graph(desk, first(desk))
    session_store.append(desk.sid, "user", "另一轮无关用户材料")
    active = model_settings.candidate(dict(base_url="https://api.openai.com/v1", model="chosen", api_key=token_hex(24)))
    monkeypatch.setattr(model_settings.sessions, "custom", lambda uid: active if uid == 1 else None)
    body = review(desk, original)
    body["selections"][1] = dict(source_id="A_001", quote=EXTRA["text"])
    desk.plan.append(sdk.text_stream("证据不足。", "stop"))
    result = graph(desk, desk.client.post(POST, json=body))
    assert len({s["id"] for s in result["sources"]}) == 2
    assert {s["chunk_id"] for s in result["sources"]} == {"A_001"}
    assert desk.bodies[-1]["model"] == "chosen"
    assert "另一轮无关用户材料" not in str(desk.bodies[-1])
    assert "金额为21元" not in str(desk.bodies[-1])
    sdk.check_usage(desk, 2)


def test_tutor_open_is_provided_but_not_a_search_result(desk, monkeypatch):
    monkeypatch.setattr(tutor_agent, "book_locate", lambda *a: dict(start=1, end=1 + len(A["text"]), page=3))
    monkeypatch.setattr(tutor_agent, "book_text", lambda _: dict(text="首" + A["text"] + "尾"))
    frames = sdk.tool_stream()
    tool = frames[1]["choices"][0]["delta"]["tool_calls"][0]
    tool["function"] = dict(name="open_passage", arguments=json.dumps({"chunk_id": "A_001"}))
    desk.plan.append(frames)
    original = graph(desk, first(desk, "本期金额为12元 [A_001 p.3]。", "/tutor"))
    source, = original["sources"]
    assert source["origin"] == "open_passage"
    assert not source["retrieved"]
    assert source["provided"]
    assert source["text"] == A["text"]
    assert source["context_range"] == [0, len(A["text"]) + 2]
    sdk.check_usage(desk, 2)


def test_disconnect_while_reviewing_cannot_publish_evidence(desk):
    original = graph(desk, first(desk))
    payload = json.dumps(review(desk, original)).encode()
    cookie = (auth.COOKIE_NAME + "=" + desk.client.cookies.get(auth.COOKIE_NAME)).encode()
    desk.plan.append(sdk.text_stream(REVIEW, "stop"))
    scope = dict(type="http", method="POST", path=POST, query_string=b"",
                 headers=[(b"content-type", b"application/json"), (b"cookie", cookie)],
                 asgi=dict(version="3.0", spec_version="2.3"))
    sent = []

    async def exchange():
        closed = asyncio.Event()
        received = False

        async def receive():
            nonlocal received
            if not received:
                received = True
                return dict(type="http.request", body=payload, more_body=False)
            await closed.wait()
            return dict(type="http.disconnect")

        async def send(message):
            if body := message.get("body"):
                sent.append(body)
                if b"event: sources" in body:
                    closed.set()
                    await asyncio.Future()

        async with asyncio.timeout(5):
            await desk.client.app(scope, receive, send)

    asyncio.run(exchange())
    assert b"event: evidence" not in b"".join(sent)
    assert history(desk)[-1]["meta"]["interrupted"]
    assert desk.records == ["ok", "aborted"]
    assert not life._RID_ACTIVE
    assert not life._LIVE


def test_mixed_labels_after_sentence_and_fragment_specific_refs(desk):
    answer = "合计需核实。[A_001 p.3]、[B_001 p.3]\n甲方 [A_001 p.3]，乙方 [B_001 p.3]。"
    data = graph(desk, first(desk, answer))
    claims = data["claims"]
    assert [answer[c["start"]:c["end"]] for c in claims] == [c["text"] for c in claims]
    assert [[r["source_id"] for r in c["refs"]] for c in claims] == [
        ["A_001", "B_001"], ["A_001"], ["B_001"],
    ]


def test_old_or_incomplete_graph_cannot_grant_access(desk):
    original = graph(desk, first(desk))
    stored = session_store._sessions[desk.sid][-1]
    stored["meta"]["interrupted"] = True
    body = review(desk, original)
    assert desk.client.post(POST, json=body).status_code == 404
    stored["meta"] = {"evidence_v1": {**original, "sources": [{"provided": True}]}}
    assert desk.client.post(POST, json=body).status_code == 409
    sdk.check_usage(desk, 1)


def test_selection_uses_one_library_snapshot_and_rejects_excess(desk, monkeypatch):
    original = graph(desk, first(desk))
    body = review(desk, original)
    calls = []
    for module in (expand_hits, store):
        monkeypatch.setattr(module, "load_chunks", lambda: calls.append(1) or desk.chunks)
    too_many = body["selections"] * 7
    assert desk.client.post(POST, json=body | {"selections": too_many}).status_code == 422
    too_long = [dict(source_id="A_001", quote="甲" * 5000) for _ in range(5)]
    assert desk.client.post(POST, json=body | {"selections": too_long}).status_code == 422
    desk.plan.append(sdk.text_stream(REVIEW, "stop"))
    graph(desk, desk.client.post(POST, json=body))
    assert calls == [1]


def test_refused_does_not_issue_reviewable_material(desk, monkeypatch):
    monkeypatch.setattr(pipeline, "retrieve", lambda *a, **kw: [])
    monkeypatch.setattr(pipeline, "near_miss_hits", lambda *a, **kw: [A])
    response = first(desk)
    assert events(response)[-1] == ("done", "refused")
    assert "event: evidence" not in response.text
    assert "evidence_v1" not in history(desk)[-1]["meta"]
    sdk.check_usage(desk, 0)
