"""Offline SDK streams through the real question and agent paths."""

import json
from contextlib import nullcontext
from hashlib import sha256
from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import bm25_store
import expand_hits
import gateway
import metrics
import pipeline
import retrieve
import session_store
import stream_lifecycle as life
import tutor_agent
from eval import run_baseline as baseline
from eval import run_tutor_eval as basic
from eval import run_tutor_hard as hard
from eval.run_prompt_injection import collect_answer
from routers import chat, security, sessions
from tests.test_frontend_stop import BROWSER, run_browser
from tests.test_sdk_stream import Wire, frame, signed_in
from tests.test_tutor_eval_calls import run_main
from tutor_budget import CallLog

QUESTION = "本期金额是多少元？"
ANSWER = "本期金额为12元 [S_001 p.3]。"
PARTIAL = ANSWER + "此外还需要说明的是，"
QUERY = {"session_id": "sample", "doc_id": "S", "problem": QUESTION, "rid": "first"}
SEARCH = "search_book"
SAVE = "save_note"
ARGS = {SEARCH: {"query": "本期金额"}, SAVE: {"title": "摘要", "body": "内容"}}
USAGE = dict(frame({}), choices=[], usage=dict(prompt_tokens=7, completion_tokens=1024, total_tokens=1031))


def text_stream(text, reason):
    frames = [frame({"role": "assistant"})]
    if text:
        frames.extend([frame({"content": text[:3]}), frame({"content": text[3:]})])
    frames.extend([frame({}, reason), USAGE])
    return frames


def tool_stream(name=SEARCH, reason="tool_calls", cut=""):
    args = json.dumps(ARGS[name], ensure_ascii=False)
    if cut == "brace":
        args = args[:-1]
    if cut == "value":
        args = args.split(":")[0] + ":"
    call = dict(index=0, id="call_1", type="function", function=dict(name=name, arguments=args))
    return [frame({"role": "assistant"}), frame({"tool_calls": [call]}), frame({}, reason), USAGE]


def install_corpus(mp, lab):
    chunks = [
        dict(id="S_001", page=3, doc_id="S", text="甲公司本期金额为12元。"),
        dict(id="S_002", page=5, doc_id="S", text="天气晴朗"),
        dict(id="S_003", page=6, doc_id="S", text="其他章节"),
    ]
    for module in (tutor_agent, retrieve, expand_hits, sessions):
        mp.setattr(module, "load_chunks", lambda: chunks)
    for module in (tutor_agent, retrieve):
        mp.setattr(module, "ensure_indexed", lambda _: None)
    for key in ("_bm25", "_chunks", "_tokenized"):
        mp.setattr(bm25_store, key, None)
    mp.setenv("FINRAG_RETRIEVE_MODE", "bm25")
    mp.setenv("FINRAG_QUERY_REWRITE", "0")

    def search(*a, **kw):
        lab.actions.append(SEARCH)
        return retrieve.retrieve(*a, **kw)

    def save(title, body, **kw):
        lab.actions.append(SAVE)
        return dict(id="unit", title=title)

    mp.setattr(tutor_agent, "retrieve", search)
    mp.setattr(tutor_agent, "persist_note", save)


@pytest.fixture
def lab(monkeypatch):
    state = SimpleNamespace(plan=[], bodies=[], wires=[], records=[], usage=[], actions=[])
    install_corpus(monkeypatch, state)
    monkeypatch.setattr(session_store, "legacy_owner", lambda: 7)
    monkeypatch.setattr(session_store, "cursor", nullcontext)
    monkeypatch.setattr(session_store, "_sessions", {})
    monkeypatch.setattr(session_store, "_mem_meta", {})
    monkeypatch.setattr(session_store, "cache", SimpleNamespace(
        get_json=lambda _: None, delete=lambda _: None, bump=lambda _: None,
    ))
    for key in ("_LIVE", "_RID_DONE", "_RID_RESULT"):
        monkeypatch.setattr(life, key, {})
    for key in ("_RID_ACTIVE", "_STOPPED"):
        monkeypatch.setattr(life, key, set())
    monkeypatch.setattr(life.rate_limit, "check", lambda _: (True, {}))
    monkeypatch.setattr(metrics, "record_request", lambda **kw: state.records.append(kw["outcome"]))
    monkeypatch.setattr(metrics, "record_llm_call", lambda **kw: state.usage.append(kw["usage"]))
    monkeypatch.setenv("DEEPSEEK_BASE_URL", "https://unit.invalid/v1")
    monkeypatch.setenv("DEEPSEEK_API_KEY", "synthetic-only-credential")
    monkeypatch.setenv("FINRAG_MODEL", "unit")
    monkeypatch.setenv("FINRAG_TUTOR_MODEL", "unit")
    monkeypatch.setenv("LANGSMITH_TRACING", "false")
    monkeypatch.setenv("LANGCHAIN_TRACING_V2", "false")
    monkeypatch.setattr(gateway, "_client", None)

    def send(transport, request):
        body = json.loads(request.read())
        assert body["stream"] is True
        state.bodies.append(body)
        if not state.plan:
            pytest.fail("unplanned model call")
        wire = Wire(state.plan.pop(0))
        state.wires.append(wire)
        return httpx.Response(200, stream=wire, headers={"content-type": "text/event-stream"})

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", send)
    app = FastAPI()
    app.include_router(chat.router)
    app.include_router(sessions.router)
    app.dependency_overrides[security.require_user] = signed_in
    with TestClient(app) as state.client:
        yield state
    if gateway._client:
        gateway._client.close()


def ask(lab, route, **params):
    response = lab.client.get(route, params=QUERY | params)
    assert response.status_code == 200
    events = []
    for block in response.text.strip().split("\n\n"):
        lines = block.splitlines()
        data = "\n".join(line[6:] for line in lines if line.startswith("data: "))
        events.append((lines[0].removeprefix("event: "), data))
    return events


def history(lab):
    return lab.client.get("/sessions/messages", params=QUERY).json()["messages"]


def receipt(lab):
    return lab.client.post("/sessions/stop", params=QUERY)


def check_usage(lab, count):
    assert len(lab.bodies) == count
    assert [w.closes for w in lab.wires] == [1] * count
    assert [u["total_tokens"] for u in lab.usage] == [1031] * count
    assert not life._LIVE
    assert not life._RID_ACTIVE


@pytest.mark.parametrize("route", ["/ask", "/tutor"])
@pytest.mark.parametrize(("reason", "answer"), [
    ("stop", ANSWER), (None, ANSWER), ("length", ANSWER), ("length", PARTIAL), ("length", ""),
])
def test_finish_reason_not_prefix_decides_completion(lab, route, reason, answer):
    if route == "/tutor":
        lab.plan.append(tool_stream())
    lab.plan.append(text_stream(answer, reason))
    events = ask(lab, route)
    user, saved = history(lab)
    assert user["content"] == QUESTION
    info = receipt(lab)
    check_usage(lab, 2 if route == "/tutor" else 1)
    if route == "/tutor":
        assert lab.actions == [SEARCH]
        assert "S_001" in lab.bodies[1]["messages"][-1]["content"]
    tokens = "".join(data for kind, data in events if kind == "token")
    if reason != "length":
        assert events[-1] == ("done", "ok")
        assert tokens == saved["content"] == answer
        assert info.json()["status"] == "finished"
        assert info.headers["X-Answer-SHA256"] == sha256(answer.encode()).hexdigest()
        assert lab.records == ["ok"]
        return
    assert events[-1] == ("done", "error")
    assert ("done", "ok") not in events
    for text in (tokens, saved["content"]):
        assert text.startswith(answer)
        assert text.count("输出上限") == 1
        assert "不完整" in text
        assert "Tutor" not in text
        if answer:
            assert text.count(answer) == 1
    assert saved["meta"]["interrupted"] is True
    assert saved["meta"]["finish_reason"] == "length"
    assert info.json()["status"] == "error"
    assert "X-Answer-SHA256" not in info.headers
    assert lab.records == ["error"]


@pytest.mark.parametrize("route", ["/ask", "/tutor"])
def test_retry_needs_new_request_and_keeps_interruption_visible(lab, route):
    lab.plan = [text_stream(ANSWER, "length"), text_stream("重问答复", "stop")]
    assert ask(lab, route)[-1] == ("done", "error")
    assert ask(lab, route) == [("done", "duplicate")]
    assert len(lab.bodies) == 1
    assert len(history(lab)) == 2
    if route == "/tutor":
        item = history(lab)[1]
        assert item["meta"]["hits_source"] == "citations"
        assert item["meta"]["finish_reason"] == "length"
        assert "hits_source" not in session_store.messages(QUERY["session_id"])[1]["meta"]
    assert ask(lab, route, rid="again")[-1] == ("done", "ok")
    assert len(history(lab)) == 4
    assert history(lab)[1]["meta"]["interrupted"]
    assert history(lab)[3]["content"] == "重问答复"
    assert lab.records == ["error", "ok"]
    check_usage(lab, 2)


@pytest.mark.parametrize("reason", ["length", "stop", None])
def test_legacy_end_retains_only_explicit_reason(monkeypatch, reason):
    log = CallLog(2, [SEARCH], [SEARCH], [SEARCH])
    end = dict(type="end", answer=ANSWER, hits=[dict(doc_id="S", page=3)], calls=log)
    if reason:
        end["finish_reason"] = reason
    monkeypatch.setattr(tutor_agent, "stream_tutor", lambda *a, **kw: iter([end]))
    item = dict(id="unit", type="text", question=QUESTION, gold_pages=[3],
                doc_id="S", must_include=["12元"], category="test")
    row, _ = run_main(monkeypatch, basic, question=item)
    assert row["strict_ok"] == (reason != "length")
    assert row["run_status"] == ("length" if reason == "length" else "ok")
    assert row["finish_reason"] == reason
    assert row["tool_executions"] == [SEARCH]


def test_known_length_cannot_pass_rescoring():
    item = dict(id="num", type="numeric", question="甲公司" + QUESTION, subject="甲公司",
                period="本期", metric="金额", unit="元", gold="12元", doc_id="S", source_page=3)
    result = dict(hit_ok=True, answer="甲公司" + ANSWER, hits=[
        dict(id="S_001", doc_id="S", page=3, text="甲公司本期金额为12元。"),
    ])
    assert baseline.score_case(item, result)["strict_ok"] is True
    row = baseline.score_case(item, dict(result, finish_reason="length"))
    assert row["run_status"] == "length"
    assert not row["strict_ok"]


def test_incomplete_save_arguments_are_not_repaired_into_a_write(lab):
    lab.plan = [tool_stream(SAVE, "tool_calls", "brace"), text_stream("不应生成", "stop")]
    events = ask(lab, "/tutor", problem="请保存为笔记")
    assert not lab.actions
    assert events[-1] == ("done", "error")
    assert "输出上限" not in str(events)
    check_usage(lab, 1)


def test_fragmented_valid_tool_input_runs_once(lab):
    first, tool, end, usage = tool_stream(SAVE)
    fn = tool["choices"][0]["delta"]["tool_calls"][0]["function"]
    args = fn["arguments"]
    fn["arguments"] = args[:6]
    rest = frame({"tool_calls": [{"index": 0, "function": {"arguments": args[6:]}}]})
    lab.plan = [[first, tool, rest, end, usage], text_stream("已经记录", "stop")]
    events = ask(lab, "/tutor", problem="请保存为笔记")
    assert lab.actions == [SAVE]
    assert events[-1] == ("done", "ok")
    check_usage(lab, 2)


@pytest.mark.parametrize("name", [SEARCH, SAVE])
@pytest.mark.parametrize("cut", ["", "brace", "value"])
def test_truncated_tool_never_runs(lab, name, cut):
    lab.plan = [tool_stream(name, "length", cut), text_stream("不应生成", "stop")]
    events = ask(lab, "/tutor", problem="请保存为笔记")
    assert name in [t["function"]["name"] for t in lab.bodies[0]["tools"]]
    assert not lab.actions
    assert events[-1] == ("done", "error")
    assert any("输出上限" in s for k, s in events if k == "token")
    assert not any(k == "notes" or "已保存" in s for k, s in events)
    assert history(lab)[1]["meta"]["interrupted"]
    check_usage(lab, 1)


@pytest.mark.parametrize("reason", ["tool_calls", "content_filter", "stop", None])
def test_only_finished_tool_turn_can_write(lab, reason):
    lab.plan = [tool_stream(SAVE, reason), text_stream("答复", "stop")]
    events = ask(lab, "/tutor", problem="请保存为笔记")
    if reason == "tool_calls":
        assert lab.actions == [SAVE]
        assert [k for k, _ in events].count("notes") == 1
        assert events[-1] == ("done", "ok")
        check_usage(lab, 2)
    else:
        assert not lab.actions
        assert events[-1] == ("done", "error")
        assert "输出上限" not in str(events)
        check_usage(lab, 1)


@pytest.mark.parametrize("route", ["/ask", "/tutor"])
def test_stopping_after_prefix_wins(lab, route):
    lab.plan = [text_stream(PARTIAL, "length")]
    endpoint = chat.ask_api if route == "/ask" else chat.tutor_api
    stream = endpoint(SimpleNamespace(state=SimpleNamespace(user={"id": 7}), client=None), **QUERY)
    first = next(e for e in stream if e.event == "token")
    assert PARTIAL.startswith(first.raw_data)
    assert receipt(lab).json()["status"] == "stopped"
    assert [e.raw_data for e in stream if e.event == "done"] == ["stopped"]
    assert lab.records == ["aborted"]
    assert history(lab)[1]["meta"] == {"stopped": True}
    assert not life._LIVE


@pytest.mark.parametrize("case", ["ask", "once", "collect", "tutor", "agent"])
def test_sync_consumers_cannot_return_length_as_complete(lab, case):
    lab.plan = [text_stream(ANSWER, "length")]
    events = []

    def consume():
        if case == "ask":
            events.extend(pipeline.ask(QUESTION, doc_id="S"))
        elif case == "once":
            pipeline.run_once(QUESTION, doc_id="S")
        elif case == "collect":
            collect_answer([dict(id="S_001", doc_id="S", text=QUESTION, page=3)], QUESTION)
        elif case == "agent":
            events.extend(tutor_agent.stream_tutor(QUESTION, doc_id="S"))
        else:
            tutor_agent.run_tutor(QUESTION, doc_id="S")

    with pytest.raises(RuntimeError, match="输出上限"):
        consume()
    if case == "agent":
        assert not any(e["type"] == "end" for e in events)
        assert "".join(e["text"] for e in events if e["type"] == "token") == ANSWER
    check_usage(lab, 1)


@pytest.mark.parametrize(("reason", "text"), [("stop", ANSWER), ("length", ANSWER), ("length", PARTIAL)])
@pytest.mark.parametrize("scoped", [True, False])
def test_baseline_does_not_pass_a_matching_prefix(lab, reason, text, scoped):
    item = dict(id="num", type="numeric", question=QUESTION, gold="12元", doc_id="S", source_page=3)
    if scoped:
        item.update(question="甲公司" + QUESTION, subject="甲公司", period="本期", metric="金额", unit="元")
        text = "甲公司" + text
    lab.plan = [text_stream(text, reason)]
    row = baseline.run_case(item)
    assert row["answer"] == text
    assert row["citation_hit"] is True
    if reason == "stop":
        assert row["run_status"] == "answered"
        assert row["strict_ok"] is (True if scoped else None)
        assert row["legacy_ok"] is True
    else:
        assert row["run_status"] == "length"
        assert row["strict_ok"] is not True
        assert row["legacy_ok"] is not True
    check_usage(lab, 1)


@pytest.mark.parametrize("module", [basic, hard])
@pytest.mark.parametrize(("reason", "text"), [("stop", ANSWER), ("length", ANSWER), ("length", PARTIAL)])
def test_tutor_evaluators_keep_usage_but_do_not_pass_length(lab, monkeypatch, module, reason, text):
    item = dict(id="unit", type="text" if module is basic else "numeric", question=QUESTION,
                gold_answer="12元", gold_pages=[3], doc_id="S", must_include=["12元"], category="test")
    lab.plan = [tool_stream(), text_stream(text, reason)]
    if module is hard:
        monkeypatch.setattr(hard, "_judge", lambda *a, **kw: pytest.fail("unexpected judge"))
    row, _ = run_main(monkeypatch, module, question=item, judge=reason == "length")
    assert row["tool_requests"] == row["tool_executions"] == row["tool_results"] == [SEARCH]
    assert row["run_status"] == ("ok" if reason == "stop" else "length")
    assert row["finish_reason"] == reason
    assert row["answer"] == text
    assert row["tool_ok"] == (reason == "stop")
    if module is basic:
        assert row["strict_ok"] == (reason == "stop")
    else:
        assert row["verdict"] == ("pass" if reason == "stop" else "fail")
    check_usage(lab, 2)


@pytest.mark.parametrize("route", ["/ask", "/tutor"])
def test_final_text_with_length_and_no_usage_reaches_desk(lab, route):
    lab.plan = [[frame({"role": "assistant"}), frame({"content": ANSWER}, "length")]]
    events = ask(lab, route)
    script = f"""
const env = await setup();
await env.submit("S", "问", {json.dumps(route == "/tutor")});
const run = env.runs.get("S");
for (const [kind, data] of {json.dumps(events)}) run.es.emit(kind, data);
console.log(JSON.stringify([run.phase, run.ui.answer.textContent]));
"""
    phase, visible = run_browser(BROWSER + script)
    assert phase == "error"
    assert visible.startswith(ANSWER)
    assert "输出上限" in visible
    assert visible == history(lab)[1]["content"]
    assert lab.wires[0].closes == 1
    assert not lab.usage
