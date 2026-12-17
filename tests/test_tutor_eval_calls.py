"""Compatibility of tool accounting and score gates in both Tutor runners."""

import io
import json
import sys
from contextlib import nullcontext
from types import SimpleNamespace

import pytest

import tutor_agent
from eval import run_tutor_eval as basic
from eval import run_tutor_hard as hard
from tests.test_tutor_calls import LocalModel
from tutor_agent import TutorRun
from tutor_budget import CallLog, TutorFailure

SEARCH = "search_book"
CALL = {"type": "tool_call", "name": SEARCH}
RESULT = {"type": "tool_result", "name": SEARCH}
QUESTION = {
    "id": "example", "category": "test", "type": "numeric", "question": "金额？",
    "gold_answer": "36万元", "gold_pages": [1], "must_include": ["36万元"],
    "requires_tools": [SEARCH], "doc_id": "A",
}


def run_main(monkeypatch, module, run=None, question=QUESTION, *, judge=False):
    rows = io.StringIO()
    summaries = []

    class MemoryPath:
        def with_name(self, name):
            return self

        def __truediv__(self, name):
            return self

        def read_text(self, **kwargs):
            return json.dumps([question])

        def mkdir(self, **kwargs):
            assert kwargs == {"exist_ok": True}

        def open(self, mode, **kwargs):
            assert mode == "w"
            return nullcontext(rows)

        def write_text(self, text, **kwargs):
            summaries.append(json.loads(text))

    def execute(*args, **kwargs):
        if isinstance(run, Exception):
            raise run
        return run

    monkeypatch.setattr(module, "Path", lambda _: MemoryPath())
    if run is not None:
        monkeypatch.setattr(module, "run_tutor", execute)
    args = ["eval"]
    if module is hard:
        args.append("--no-embed")
        if not judge:
            args.append("--no-judge")
    monkeypatch.setattr(sys, "argv", args)
    module.main()
    return json.loads(rows.getvalue()), summaries[0]


@pytest.mark.parametrize("module", [basic, hard])
@pytest.mark.parametrize("steps", [[CALL], [CALL, RESULT], [CALL, RESULT, CALL, RESULT]])
def test_old_typed_steps_keep_request_multiplicity_without_claiming_execution(monkeypatch, module, steps):
    run = SimpleNamespace(answer="36万元", hits=[{"doc_id": "A", "page": 1}], steps=steps)
    row, summary = run_main(monkeypatch, module, run)
    assert row["tools"] == row["tool_requests"] == [SEARCH] * steps.count(CALL)
    assert row["tools_source"] == "requests"
    assert row["tool_executions"] is None
    assert row["model_calls"] is None
    assert row["tool_ok"]
    if module is hard:
        assert row["gate_ok"]
        assert row["verdict"] == "pass"
        assert summary["verdicts"] == {"pass": 1, "review": 0, "fail": 0}
    else:
        assert row["strict_ok"]


@pytest.mark.parametrize("module", [basic, hard])
@pytest.mark.parametrize("steps", [[RESULT], [{"name": SEARCH}], []])
def test_old_missing_or_return_only_steps_are_unknown(monkeypatch, module, steps):
    run = TutorRun(answer="36万元", hits=[{"doc_id": "A", "page": 1}], steps=steps)
    row, _ = run_main(monkeypatch, module, run)
    assert row["tool_executions"] is None
    assert row["tools_source"] == "unknown"
    assert row["tools"] is None
    assert not row["tool_ok"]
    if module is hard:
        assert not row["gate_ok"]
        assert row["verdict"] == "fail"


def test_legacy_stream_end_is_not_a_measured_zero(monkeypatch):
    def old_stream(*args, **kwargs):
        yield {"type": "step", "step_type": "tool_call", "name": SEARCH}
        yield {"type": "step", "step_type": "tool_result", "name": SEARCH}
        yield {"type": "end", "answer": "36万元", "hits": [{"doc_id": "A", "page": 1}]}

    monkeypatch.setattr(tutor_agent, "stream_tutor", old_stream)
    run = tutor_agent.run_tutor(QUESTION["question"])
    assert run.calls is None
    row, _ = run_main(monkeypatch, hard, run)
    assert row["tools"] == [SEARCH]
    assert row["tools_source"] == "requests"
    assert row["tool_executions"] is None


@pytest.mark.parametrize("module", [basic, hard])
def test_known_zero_beats_steps(monkeypatch, module):
    calls = CallLog(model_calls=1, requests=[SEARCH])
    run = TutorRun(answer="36万元", hits=[{"doc_id": "A", "page": 1}], steps=[CALL, RESULT], calls=calls)
    row, _ = run_main(monkeypatch, module, run)
    assert row["tools_source"] == "executions"
    assert row["tool_requests"] == [SEARCH]
    assert row["tool_executions"] == row["tools"] == []
    assert row["tool_results"] == []
    assert not row["tool_ok"]


@pytest.mark.parametrize("module", [basic, hard])
def test_failed_run_preserves_known_calls_without_tool_credit(monkeypatch, module):
    calls = CallLog(model_calls=2, requests=[SEARCH, SEARCH], executions=[SEARCH], results=[SEARCH])
    row, _ = run_main(monkeypatch, module, TutorFailure("tool_limit", calls))
    assert row["run_status"] == "tool_limit"
    assert row["tool_requests"] == [SEARCH, SEARCH]
    assert row["tools"] == row["tool_results"] == [SEARCH]
    assert not row["tool_ok"]
    if module is hard:
        assert row["verdict"] == "fail"


@pytest.mark.parametrize("module", [basic, hard])
def test_opaque_failure_does_not_invent_empty_log(monkeypatch, module, capsys):
    row, _ = run_main(monkeypatch, module, RuntimeError("private_detail"))
    assert "private_detail" not in capsys.readouterr().out
    assert row["run_status"] == "error"
    assert row["tools_source"] == "unknown"
    assert row["model_calls"] is None
    assert row["tools"] is None


@pytest.mark.parametrize(("amount", "page", "gate", "verdict"), [
    ("36万元", 1, True, "pass"), ("37万元", 1, True, "fail"), ("36万元", 2, False, "fail"),
])
def test_call_source_does_not_relax_other_gates(monkeypatch, amount, page, gate, verdict):
    calls = CallLog(model_calls=2, requests=[SEARCH], executions=[SEARCH], results=[SEARCH])
    row, _ = run_main(monkeypatch, hard, TutorRun(answer=amount, hits=[{"doc_id": "A", "page": page}], calls=calls))
    assert row["gate_ok"] is gate
    assert row["verdict"] == verdict


@pytest.mark.parametrize("module", [basic, hard])
@pytest.mark.parametrize(("doc", "pages", "candidates", "matched"), [
    ("A", [7], [("A", 7)], True),
    ("A", [7], [("B", 7)], False),
    ("A", [7], [("A", 8)], False),
    ("A", [7], [(None, 7)], False),
    ("A", [7], [("", 7)], False),
    (None, [7], [("A", 7)], False),
    (None, [7], [(None, 7)], False),
    ("A", [7, 9], [("A", "9")], True),
    ("A", [7, 9], [("B", 7), ("A", 8)], False),
    ("A", [7, 9], [("B", 7), (None, 9), ("A", 9)], True),
    ("A", [7], [], False),
    ("A", [], [("B", 7)], True),
    ("A", [7], None, False),
])
def test_tutor_evidence_through_graph(monkeypatch, module, doc, pages, candidates, matched):
    question = dict(QUESTION, question="36万元", doc_id=doc, gold_pages=pages)
    hits = [
        {"id": f"A_{i}", "page": page, "text": "36万元", **({"doc_id": source} if source is not None else {})}
        for i, (source, page) in enumerate(candidates or [])
    ]
    scopes = []

    def retrieve(*args, **kwargs):
        scopes.append(kwargs["doc_ids"])
        if candidates is None:
            raise RuntimeError("synthetic_failure")
        return hits

    model = LocalModel(plan=[[SEARCH]], prefix="")
    monkeypatch.setattr(tutor_agent, "_llm", lambda: model)
    monkeypatch.setattr(tutor_agent, "load_chunks", list)
    monkeypatch.setattr(tutor_agent, "ensure_indexed", lambda _: None)
    monkeypatch.setattr(tutor_agent, "ensure_bm25", lambda _: None)
    monkeypatch.setattr(tutor_agent, "retrieve", retrieve)
    row, summary = run_main(monkeypatch, module, question=question)
    ok = candidates is not None
    assert scopes == [[doc] if doc else None]
    assert row["run_status"] == ("ok" if ok else "error")
    assert row["tools_source"] == "executions"
    assert row["tool_requests"] == model.requests == row["tools"] == row["tool_executions"] == [SEARCH]
    assert row["tool_results"] == ([SEARCH] if ok else [])
    assert row["tool_ok"] is ok
    assert [h["doc_id"] for h in row["hits"]] == [h.get("doc_id") for h in hits]
    assert row["evidence_ok"] is matched
    if module is basic:
        assert basic.evidence_ok(question, hits) is matched
        assert row["answer_ok"] is ok
        assert row["strict_ok"] is matched
        assert summary["strict_ok"] == summary["evidence_ok"] == int(matched)
    else:
        assert row["gate_ok"] is matched
        assert row["verdict"] == ("pass" if matched else "fail")
        assert summary["verdicts"][row["verdict"]] == 1


@pytest.mark.parametrize("module", [basic, hard])
@pytest.mark.parametrize(("answer", "refused"), [("无法回答", True), ("36万元", False)])
def test_tutor_refusal_does_not_require_a_matching_page(monkeypatch, module, answer, refused):
    question = dict(QUESTION, type="refuse")
    run = TutorRun(answer=answer, hits=[{"doc_id": "B", "page": 1}], steps=[CALL, RESULT])
    row, _ = run_main(monkeypatch, module, run, question)
    assert row["evidence_ok"]
    assert row["tools_source"] == "requests"
    assert row["tools"] == [SEARCH]
    assert row["tool_executions"] is None
    assert row["gate_ok" if module is hard else "strict_ok"] is refused


@pytest.mark.parametrize("module", [basic, hard])
def test_legacy_page_only_hit_cannot_pass(monkeypatch, module):
    run = SimpleNamespace(answer="36万元", hits=[{"page": 1}], steps=[CALL, RESULT])
    row, _ = run_main(monkeypatch, module, run)
    assert row["tools_source"] == "requests"
    assert row["tools"] == [SEARCH]
    assert row["tool_ok"]
    assert not row["evidence_ok"]
    assert not row["gate_ok" if module is hard else "strict_ok"]


@pytest.mark.parametrize(("hit", "matched"), [
    ({"doc_id": "A", "page": 1}, True),
    ({"doc_id": "B", "page": 1}, False),
    ({"doc_id": "A", "page": 2}, False),
    ({"id": "A_1", "page": 1}, False),
    ({"doc_id": " ", "page": 1}, False),
    ({"doc_id": "A", "page": None}, False),
])
def test_tutor_evidence_location(hit, matched):
    assert basic.evidence_ok(QUESTION, [hit]) is matched


def test_hard_judge_only_prioritizes_matching_document_pages(monkeypatch):
    prompts = []

    class LocalJudge:
        def __init__(self, **kwargs):
            pass

        def invoke(self, messages):
            prompts.append(messages[-1]["content"])
            return SimpleNamespace(content='{"correct": 1, "complete": 1, "faithful": 1}')

    monkeypatch.setattr(hard, "os", SimpleNamespace(environ={}, getenv=lambda key, default=None: default or "offline"))
    monkeypatch.setattr(hard, "ChatOpenAI", LocalJudge)
    hits = [
        {"id": "first", "doc_id": "B", "page": 1, "text": "x" * 321 + "wrong-tail"},
        {"id": "second", "doc_id": "A", "page": 1, "text": "y" * 321 + "right-tail"},
    ]
    run = TutorRun(answer="36万元", hits=hits, steps=[CALL, RESULT])
    row, _ = run_main(monkeypatch, hard, run, judge=True)
    assert row["gate_ok"]
    assert row["verdict"] == "pass"
    assert len(prompts) == 1
    assert "right-tail" in prompts[0]
    assert "wrong-tail" not in prompts[0]
    assert prompts[0].index("[second p.1]") < prompts[0].index("[first p.1]")
