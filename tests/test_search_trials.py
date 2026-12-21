from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from langchain_core.messages import ToolMessage

import tutor_agent
from eval.evidence_cases import trials
from eval.evidence_ranking import compare, coverage, lexical, scope, search_once
from eval.run_search_trials import agent_search, audit, plan
from tests.test_tutor_calls import LocalModel
from tutor_evidence import final_request

CASES = {c.name: c for c in trials()}


@pytest.mark.parametrize(("name", "followup"), [("lookup", "青鹭"), ("workorder", "PX731")])
def test_two_hop_control_needs_the_second_lookup(name, followup):
    case = CASES[name]
    backend = lexical(case.rows)
    ids = [r["id"] for r in search_once(case, backend)]
    assert case.required[0] in ids
    assert coverage(case, ids) == 0.5
    assert coverage(case, ids + [r["id"] for r in search_once(case, backend, followup)]) == 1


def test_experiment_scope_and_missing_answer():
    case = CASES["missing"]
    rows = case.rows + CASES["one"].rows
    assert coverage(case, []) is None
    assert scope(rows) != scope(case.rows)
    assert all(h["doc_id"] in scope(case.rows) for h in search_once(case, lexical(rows)))
    assert len(list(plan(2))) == 4 * len(CASES)
    for name in CASES:
        runs = [method for _, case, method in plan(2) if case.name == name]
        assert runs[:2] == runs[2:][::-1]


def test_measure_first_visible_and_cited_separately():
    case = CASES["workorder"]
    rows = [r for r in case.rows if r["id"] in case.required]
    report = audit(case, "[维修日志_1 p.1] [维修日志_2 p.2]", rows, [["维修日志_1"], ["维修日志_7"]])
    assert report["first_coverage"] == report["cited_coverage"] == 0.5
    assert report["visible_coverage"] == 1
    assert report["citation_errors"] == ["unknown"]


def test_rankers_run_on_supplied_public_rows_only(monkeypatch):
    import retrieve

    case = CASES["lookup"]
    monkeypatch.setattr(retrieve, "rerank_hits", lambda q, hits, top_n: hits[:top_n])
    report = list(compare(case, lambda rows, q, k, doc_ids: lexical(rows)(q, k, doc_ids)))
    assert [row["mode"] for row in report] == ["bm25", "vector", "rrf", "rrf_rerank"]
    assert all(len(row["found"]) <= row["k"] for row in report)
    narrow = list(compare(case, lambda rows, q, k, doc_ids: lexical(rows)(q, k, doc_ids), k=1))
    assert all(row["k"] == len(row["found"]) == 1 for row in narrow)


def test_last_answer_context_uses_only_returned_tool_messages():
    message = ToolMessage(name="search_book", content="result", tool_call_id="x")
    request = SimpleNamespace(messages=[message, message], override=Mock())
    rows = {"result": [CASES["one"].rows[0]], "unused": [CASES["one"].rows[-1]]}
    _, shown = final_request(request, "question", rows)
    assert shown == rows["result"]
    payload = request.override.call_args.kwargs
    assert payload["tools"] == []
    assert rows["unused"][0]["text"] not in str(payload)
    assert shown[0]["text"] in str(payload)


@pytest.mark.parametrize("reserved", [True, False])
def test_budget_retains_failed_search_trace_and_never_adds_calls(monkeypatch, reserved):
    model = LocalModel(plan=[["search_book"], [] if reserved else ["search_book"]])
    monkeypatch.setattr(tutor_agent, "_llm", lambda: model)
    monkeypatch.setenv("FINRAG_TUTOR_MAX_ROUNDS", "2")
    case = CASES["one"]
    row = agent_search(replace(case, rows=[dict(h, text="摘要 " + h["text"]) for h in case.rows]), reserved)
    assert row.get("error") == (None if reserved else "model_limit")
    assert row["calls"] == 2
    assert row["elapsed_ms"] >= 0
    assert row["searches"]
    assert row["shown"]
    assert row["reserved"] is reserved
    if not reserved:
        assert row["first_ms"] is None
        assert row["cited_coverage"] is None


@pytest.mark.parametrize("reason", ["empty", "length", "tool_markup"])
def test_invalid_final_answers_are_not_completions(monkeypatch, reason):
    import gateway
    from eval.run_search_trials import single
    from tutor_budget import CallLog, TutorOutputLimit

    def graph(*args, **kwargs):
        log = CallLog(model_calls=2)
        if reason == "length":
            raise TutorOutputLimit(log, "partial")
        if reason == "tool_markup":
            log.first_answer_ms = 1.0
        yield dict(type="end", calls=log, answer="fallback" if reason == "empty" else "<｜DSML｜ calls>")

    def chat(*args, **kwargs):
        if reason == "length":
            raise gateway.OutputLimitError()
        text = "  " if reason == "empty" else "<tool_call>"
        yield SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(content=text))])

    monkeypatch.setattr(tutor_agent, "stream_tutor", graph)
    monkeypatch.setattr(gateway, "chat", chat)
    for row in [single(CASES["one"]), agent_search(CASES["one"])]:
        assert row["error"] == reason
        assert row["elapsed_ms"] >= 0
        assert row["cited_coverage"] is None
        assert "answer" not in row
    assert row["calls"] == 2
