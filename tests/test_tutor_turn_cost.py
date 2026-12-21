from types import SimpleNamespace as NS

import pytest
from langchain_core.messages import AIMessage, AIMessageChunk

import metrics
import tutor_agent
import tutor_budget
from eval.tutor_calls import ToolReport, run_case
from tutor_budget import CallLog
from tutor_evidence import TutorEvidence


def test_search_counts_respect_scope_versions_and_new_turns():
    a = dict(doc_id="A", id="same", text="part", page=1)
    b = dict(a, doc_id="B")
    log = CallLog()
    evidence = TutorEvidence(searches=log.searches)
    for hits in [[a, b], [b, a], [], [dict(a, text="changed")]]:
        evidence.search("private", 3, [], lambda *x, rows=hits, **kw: rows, hits, [])
    assert [(s["new"], s["repeated"]) for s in log.searches] == [(2, 0), (0, 2), (0, 0), (1, 0)]
    assert all(set(s) == {"new", "repeated", "returned", "retrieval_ms"} for s in log.searches)
    assert CallLog().searches == []


@pytest.mark.parametrize(("total", "expected"), [(7, 14), (999, None), (False, None)])
def test_callback_validates_reports_and_deduplicates_run_ids(total, expected):
    log = CallLog(model_calls=2)
    callback, = metrics.usage_callback(measurements=log.usage)
    for i in (1, 2):
        callback.on_chat_model_start({}, [], run_id=i)
    for i in (2, 2, 1):
        report = dict(prompt_tokens=5, completion_tokens=2, total_tokens=7 if i == 2 else total)
        callback.on_llm_end(NS(llm_output={"token_usage": report}), run_id=i)
    data = ToolReport(log).fields()["usage"]
    assert data["total_tokens"] == expected
    assert data["reported_calls"] == (2 if expected else 1)
    assert data["complete"] == bool(expected)
    log.model_calls += 1
    assert ToolReport(log).fields()["usage"]["total_tokens"] is None


@pytest.mark.parametrize(("parts", "expected"), [([], None), ([" ", "answer"], 2000), (["wait", None, "answer"], 3000)])
def test_first_answer_ignores_tools_whitespace_and_fallback(monkeypatch, parts, expected):
    now = [0]

    class Graph:
        def stream(self, *args, **kwargs):
            for now[0], text in enumerate(parts, 1):
                if text is None:
                    call = dict(name="search_book", args={}, id="one")
                    msg = AIMessage(content="wait", tool_calls=[call])
                    yield dict(type="updates", data={"model": {"messages": [msg]}})
                else:
                    yield dict(type="messages", data=(AIMessageChunk(content=text), dict(langgraph_node="model")))
            if parts:
                yield dict(type="updates", data={"model": {"messages": [AIMessage(content="answer")]}})

    for module in (tutor_agent, tutor_budget):
        monkeypatch.setattr(module, "perf_counter", lambda: now[0])
    for name in ["load_chunks", "ensure_indexed", "ensure_bm25", "_make_tools", "_llm"]:
        monkeypatch.setattr(tutor_agent, name, lambda *a, **kw: [])
    monkeypatch.setattr(tutor_agent, "create_agent", lambda *a, **kw: Graph())
    status, _, _, report = run_case(tutor_agent.run_tutor, "question")
    assert status == "ok"
    assert report.fields()["first_answer_ms"] == expected
