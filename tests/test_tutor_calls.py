"""Run the real synchronous agent graph with local model and storage doubles."""

import io
import json
import sys
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from threading import Barrier
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, HumanMessage
from langchain_core.outputs import ChatGeneration, ChatResult

import main
import stream_lifecycle
import tutor_agent as tutor
from eval import run_tutor_eval as runner
from eval import run_tutor_hard as hard
from tutor_budget import TutorFailure

READ = "list_notes"
WRITE = "save_note"
SEARCH = "search_book"
SAVE_REQUEST = "请把这段内容保存为笔记"
DETAIL = "private_exception_detail"


class LocalModel(BaseChatModel):
    plan: list[list[str]]
    prefix: str = "已回答"
    calls: int = 0
    requests: list[str] = []
    missing_arguments: bool = False
    bound: list[str] = []

    @property
    def _llm_type(self):
        return "local"

    def bind_tools(self, tools, **kwargs):
        self.bound = [t.name for t in tools]
        return self

    def _generate(self, messages, **kwargs):
        self.calls += 1
        if self.calls > 45:
            pytest.fail("agent did not stop")
        batch = self.plan.pop(0) if self.plan else []
        if batch == ["fail"]:
            raise RuntimeError(DETAIL)
        self.requests.extend(batch)
        args = {WRITE: {"title": "要点", "body": "内容"}, SEARCH: {"query": "摘要"},
                "open_passage": {"chunk_id": "part"}}
        if self.missing_arguments:
            args = {}
        calls = [
            {"name": name, "id": f"{self.calls}-{i}", "args": args.get(name, {})}
            for i, name in enumerate(batch)
        ]
        question = next(msg.content for msg in messages if isinstance(msg, HumanMessage))
        message = AIMessage(content="" if batch else self.prefix + question, tool_calls=calls)
        return ChatResult(generations=[ChatGeneration(message=message)])


@pytest.fixture
def backend(monkeypatch):
    state = SimpleNamespace(executed=[], returned=[], barrier=None, broken=False)
    monkeypatch.delenv("FINRAG_TUTOR_MAX_ROUNDS", raising=False)
    monkeypatch.setattr(tutor, "load_chunks", list)
    monkeypatch.setattr(tutor, "ensure_indexed", lambda _: None)
    monkeypatch.setattr(tutor, "ensure_bm25", lambda _: None)

    def serve(plan, **kwargs):
        model = LocalModel(plan=plan, **kwargs)
        monkeypatch.setattr(tutor, "_llm", lambda: model)
        return model

    def call(name, result):
        state.executed.append(name)
        if state.barrier:
            state.barrier.wait(timeout=5)
        if state.broken:
            raise RuntimeError(DETAIL)
        state.returned.append(name)
        return result

    state.serve = serve
    monkeypatch.setattr(tutor, "list_saved_notes", lambda **kw: call(READ, []))
    monkeypatch.setattr(tutor, "retrieve", lambda *a, **kw: call(SEARCH, []))
    monkeypatch.setattr(tutor, "persist_note", lambda title, body, **kw: call(
        WRITE, {"id": "local", "path": "memory", "title": title}
    ))
    return state


@pytest.mark.parametrize(("rounds", "limit"), [(None, 12), (3, 3), (20, 20)])
@pytest.mark.parametrize("at_limit", [False, True])
def test_model_can_finish_up_to_limit(backend, monkeypatch, rounds, limit, at_limit):
    if rounds:
        monkeypatch.setenv("FINRAG_TUTOR_MAX_ROUNDS", str(rounds))
    calls = limit if at_limit else limit - 1
    model = backend.serve([[READ]] * (calls - 1))
    result = tutor.run_tutor("问题")
    assert result.answer == "已回答问题"
    assert model.calls == calls
    assert model.requests == backend.executed == backend.returned == [READ] * (calls - 1)
    assert Counter(step["type"] for step in result.steps) == {
        "tool_call": calls - 1, "tool_result": calls - 1,
    }


@pytest.mark.parametrize(("rounds", "limit"), [(None, 12), (1, 1), (3, 3), (20, 20)])
def test_model_loop_ends_without_a_synthetic_answer(backend, monkeypatch, rounds, limit):
    if rounds:
        monkeypatch.setenv("FINRAG_TUTOR_MAX_ROUNDS", str(rounds))
    model = backend.serve([[READ]] * (limit + 2))
    events = []
    with pytest.raises(RuntimeError, match="上限"):
        events.extend(tutor.stream_tutor("问题"))
    assert model.calls == limit
    assert model.requests == backend.executed == backend.returned == [READ] * limit
    assert all(event["type"] == "step" for event in events)


@pytest.mark.parametrize(("rounds", "limit"), [(None, 32), (20, 40)])
@pytest.mark.parametrize("remaining", [0, 1])
def test_tool_budget_is_usable_through_last_slot(backend, monkeypatch, rounds, limit, remaining):
    if rounds:
        monkeypatch.setenv("FINRAG_TUTOR_MAX_ROUNDS", str(rounds))
    model = backend.serve([[READ] * (limit - remaining - 1), [WRITE]])
    run = tutor.run_tutor(SAVE_REQUEST)
    assert run.answer == f"已回答{SAVE_REQUEST}"
    assert len(run.notes_saved) == 1
    assert model.calls == 3
    assert model.requests == backend.executed == backend.returned
    assert len(backend.executed) == limit - remaining


@pytest.mark.parametrize(("rounds", "limit"), [(None, 32), (20, 40)])
@pytest.mark.parametrize("first", [0, 1, 2])
def test_tool_overflow_stops_before_another_model_or_write(backend, monkeypatch, rounds, limit, first):
    if rounds:
        monkeypatch.setenv("FINRAG_TUTOR_MAX_ROUNDS", str(rounds))
    batches = [[READ] * (limit - first), [READ] * first + [WRITE, READ]]
    model = backend.serve(batches)
    events = []
    with pytest.raises(RuntimeError, match="上限"):
        events.extend(tutor.stream_tutor(SAVE_REQUEST))
    assert model.calls == 2
    assert len(model.requests) == limit + 2
    assert backend.executed == backend.returned == [READ] * limit
    assert sum(e.get("step_type") == "tool_result" for e in events) == limit
    assert all(e["type"] == "step" for e in events)


@pytest.mark.parametrize("question", [
    "概括一下", "不要存笔记", "‘记下来’是什么意思？", "怎样保存为笔记？",
    "请打开合成段落回答问题。", "请回答即可，不要把上面的内容记下来。", "不要保存笔记。",
    "他对小李说：「请保存笔记。」", "「请帮我记下来」是什么意思？", "请总结这段内容但不要保存为笔记。",
    "请总结这段内容并保存为笔记吗？", "如果需要请打开合成段落并记笔记。",
    "请解释“请打开合成段落并记笔记。”的意思。", "请转述他要求打开合成段落并记笔记。",
    "请总结他要求打开合成段落并记笔记。", "请先阅读原文，如果合适就记下来。",
    "请总结他让你打开这段内容并记笔记。", "请总结老师希望你阅读这一节并记笔记。",
])
def test_model_cannot_authorize_a_write(backend, question):
    model = backend.serve([[WRITE]])
    with pytest.raises(RuntimeError, match="笔记"):
        tutor.run_tutor(question, history=[{"role": "user", "content": SAVE_REQUEST}])
    assert model.requests == [WRITE]
    assert not backend.executed
    assert model.calls == 1


def test_parallel_tools_run_and_independent_graphs_do_not_share_limits(backend, monkeypatch):
    monkeypatch.setenv("FINRAG_TUTOR_MAX_ROUNDS", "2")
    backend.barrier = Barrier(2)
    backend.serve([[READ, READ]])
    assert tutor.run_tutor("第一问").answer == "已回答第一问"
    backend.barrier = None
    monkeypatch.setattr(tutor, "_llm", lambda: LocalModel(plan=[[READ] * 32]))
    with ThreadPoolExecutor(max_workers=2) as pool:
        runs = list(pool.map(tutor.run_tutor, ("甲", "乙")))
    assert [run.answer for run in runs] == ["已回答甲", "已回答乙"]
    assert backend.executed == backend.returned == [READ] * 66


def evaluate(monkeypatch, question="问题", *, module=runner):
    conditions = (dict(type="numeric", gold_answer=question, requires_tools=[SEARCH]) if module is hard
              else dict(type="text", must_include=["已回答问题"]))
    item = dict(question=question, id="case", category="sample", gold_pages=[], **conditions)
    summaries, rows = [], io.StringIO()
    target = SimpleNamespace(
        read_text=lambda **kw: json.dumps([item]),
        open=lambda *a, **kw: nullcontext(rows),
        write_text=lambda text, **kw: summaries.append(json.loads(text)),
    )

    class Paths:
        def mkdir(self, **kw):
            assert kw == {"exist_ok": True}

        def with_name(self, name):
            return self if name == "runs" else target

        def __truediv__(self, name):
            return target

    monkeypatch.setattr(module, "Path", lambda _: Paths())
    monkeypatch.setattr(sys, "argv", ["eval", "--no-embed", "--no-judge"] if module is hard else ["eval"])
    module.main()
    return json.loads(rows.getvalue()), summaries[0]


@pytest.mark.parametrize("plan", [[[SEARCH]], [[SEARCH], [SEARCH]], [[SEARCH, SEARCH]]])
def test_hard_counts_executions_from_live_graph(backend, monkeypatch, plan):
    model = backend.serve(plan, prefix="")
    row, summary = evaluate(monkeypatch, "36万元", module=hard)
    assert row["tools"] == backend.executed == [SEARCH] * sum(map(len, plan))
    assert row["tool_requests"] == model.requests
    assert row["tool_results"] == backend.returned
    assert row["model_calls"] == model.calls
    assert row["verdict"] == "pass"
    assert summary["verdicts"]["pass"] == 1


def test_hard_does_not_credit_invalid_arguments(backend, monkeypatch):
    backend.serve([[SEARCH]], prefix="").missing_arguments = True
    row, summary = evaluate(monkeypatch, "36万元", module=hard)
    assert row["tool_requests"] == [SEARCH]
    assert row["tools"] == backend.executed == []
    assert row["tool_results"] == backend.returned == []
    assert not row["tool_ok"]
    assert summary["verdicts"]["fail"] == 1


def test_eval_counts_real_calls_once_and_preserves_repeated_names(backend, monkeypatch):
    model = backend.serve([[SEARCH], [SEARCH]])
    row, summary = evaluate(monkeypatch)
    assert row["tools"] == backend.executed == [SEARCH, SEARCH]
    assert row["tool_requests"] == model.requests
    assert row["tool_results"] == backend.returned
    assert row["model_calls"] == model.calls == 3
    assert row["strict_ok"]
    assert row["tool_ok"]
    assert summary["strict_ok"] == summary["tool_ok"] == 1


def test_rejected_arguments_are_not_executions(backend, monkeypatch):
    model = backend.serve([[SEARCH]])
    model.missing_arguments = True
    row, _ = evaluate(monkeypatch)
    assert row["tool_requests"] == model.requests == [SEARCH]
    assert row["tools"] == backend.executed == []
    assert row["tool_results"] == backend.returned == []
    assert not row["strict_ok"]


@pytest.mark.parametrize("question", ["请存笔记", "帮我记下来", "请保存这条笔记", "请将这段话记下来"])
def test_explicit_save_commands_authorize_the_write(backend, question):
    backend.serve([[WRITE]])
    run = tutor.run_tutor(question)
    assert len(run.notes_saved) == 1
    assert backend.executed == backend.returned == [WRITE]


@pytest.mark.parametrize("failure", ["model_limit", "tool_limit", "model_error", "tool_error", "write_denied"])
def test_eval_keeps_partial_counts_without_passing(backend, monkeypatch, capsys, failure):
    monkeypatch.setenv("FINRAG_TUTOR_MAX_ROUNDS", "2")
    plans = {
        "model_limit": [[SEARCH], [SEARCH]],
        "tool_limit": [[READ] * 32 + [SEARCH]],
        "model_error": [[SEARCH], ["fail"]],
        "tool_error": [[SEARCH]],
        "write_denied": [[WRITE]],
    }
    backend.broken = failure == "tool_error"
    model = backend.serve(plans[failure])
    row, summary = evaluate(monkeypatch)
    assert DETAIL not in capsys.readouterr().out + json.dumps(row)
    assert not row["answer_ok"]
    assert not row["strict_ok"]
    assert not row["tool_ok"]
    assert summary["strict_ok"] == 0
    assert row["run_status"] != "ok"
    assert row["model_calls"] == model.calls
    assert row["tool_requests"] == model.requests
    assert row["tools"] == backend.executed
    assert row["tool_results"] == backend.returned
    assert WRITE not in backend.executed


def route(monkeypatch, problem):
    records, history = [], []
    monkeypatch.setattr(stream_lifecycle, "get", lambda _: [])
    monkeypatch.setattr(stream_lifecycle, "session_exists", lambda _: True)
    monkeypatch.setattr(stream_lifecycle, "append", lambda sid, role, text, doc_id, **kw:
                        history.append((role, text, kw.get("meta"))))
    monkeypatch.setattr(main.auth, "user_from_request", lambda _: {"id": 1})
    monkeypatch.setattr(stream_lifecycle.rate_limit, "check", lambda _: (True, {}))
    monkeypatch.setattr(stream_lifecycle.metrics, "record_request", lambda **kw: records.append(kw))
    response = TestClient(main.app).get("/tutor", params={"problem": problem, "session_id": "s2-1-budget"})
    assert response.status_code == 200
    assert [item[0] for item in history] == ["user", "assistant"]
    return response, history[-1], [r["outcome"] for r in records]


@pytest.mark.parametrize("plan", [[[READ], [READ]], [[READ] * 33], [[WRITE]], [["fail"]]])
def test_route_does_not_report_success_or_internal_detail(backend, monkeypatch, plan):
    monkeypatch.setenv("FINRAG_TUTOR_MAX_ROUNDS", "2")
    backend.serve(plan)
    response, assistant, outcomes = route(monkeypatch, "问题")
    assert response.text.endswith("event: done\ndata: error\n\n")
    assert outcomes == ["error"]
    assert assistant[2] == {"interrupted": True}
    for private in (DETAIL, "limit", "Traceback", "FINRAG_"):
        assert private not in response.text + assistant[1]
    assert WRITE not in backend.executed


@pytest.mark.parametrize("case", ["saved", "denied", "over", "invalid", "mixed"])
def test_save_result_requires_its_own_successful_write(backend, monkeypatch, case):
    plans = {"over": [[READ] * 32 + [WRITE]], "mixed": [[WRITE] + [READ] * 31 + [WRITE]]}
    model = backend.serve(plans.get(case, [[WRITE]]))
    if case == "invalid":
        def reject(*a, **kw):
            raise ValueError(DETAIL)

        monkeypatch.setattr(tutor, "persist_note", reject)
    problem = "概括一下" if case == "denied" else "请保存笔记"
    response, assistant, outcomes = route(monkeypatch, problem)
    steps = [json.loads(frame.split("data: ", 1)[1]) for frame in response.text.split("\n\n")
             if frame.startswith("event: step\n")]
    saved = [step for step in steps if step["label"] == "已保存笔记"]
    expected = int(case in {"saved", "mixed"})
    assert len(saved) == backend.executed.count(WRITE) == expected
    assert all(step["type"] == "tool_result" for step in saved)
    assert DETAIL not in str(steps)
    assert model.requests.count(WRITE) == (2 if case == "mixed" else 1)
    if case == "saved":
        assert response.text.endswith("event: done\ndata: ok\n\n")
        assert "event: notes\n" in response.text
        assert outcomes == ["ok"]
        assert assistant[1] == f"已回答{problem}"
    else:
        assert response.text.endswith("event: done\ndata: error\n\n")
        assert outcomes == ["error"]
        assert assistant[2] == {"interrupted": True}
        assert "event: notes\n" not in response.text


@pytest.mark.parametrize("question", [
    "请打开合成段落并记笔记。", "请总结这段内容并保存为笔记。",
    "帮我阅读这一节，然后把要点存成笔记。", "请先概括原文，再记下来。",
])
def test_coordinated_save_is_authorized(backend, monkeypatch, question):
    model = backend.serve([[WRITE]])
    response, assistant, outcomes = route(monkeypatch, question)
    assert WRITE in model.bound
    assert backend.executed == backend.returned == [WRITE]
    results = [json.loads(frame.split("data: ", 1)[1]) for frame in response.text.split("\n\n")
               if frame.startswith("event: step\n")]
    assert [step["label"] for step in results if step["type"] == "tool_result"] == ["已保存笔记"]
    assert response.text.count("event: notes\n") == 1
    assert response.text.endswith("event: done\ndata: ok\n\n")
    assert outcomes == ["ok"]
    assert assistant[1] == f"已回答{question}"


@pytest.mark.parametrize(("rounds", "limit"), [(12, 32), (3, 5)])
def test_authorized_last_write_is_blocked_by_budget(backend, monkeypatch, rounds, limit):
    monkeypatch.setattr(tutor, "_step_limits", lambda: (rounds, limit))
    monkeypatch.setattr(tutor, "load_chunks", lambda: [{"id": "part", "doc_id": "doc"}])
    opens = []
    monkeypatch.setattr(tutor, "book_locate", lambda *a: opens.append(a) or {"start": 0, "end": 1})
    monkeypatch.setattr(tutor, "book_text", lambda _: {"text": "段落"})
    plan = [["open_passage"] * (limit - 1), ["open_passage", WRITE]]
    model = backend.serve(plan)
    question = "请打开合成段落并记笔记。"
    response, assistant, outcomes = route(monkeypatch, question)
    assert WRITE in model.bound
    assert model.calls == 2
    assert model.requests == ["open_passage"] * limit + [WRITE]
    assert len(opens) == limit
    assert backend.executed == []
    assert "event: notes" not in response.text
    labels = [json.loads(f.split("data: ", 1)[1])["label"] for f in response.text.split("\n\n")
              if f.startswith("event: step\n")]
    assert "已保存笔记" not in labels
    assert response.text.endswith("event: done\ndata: error\n\n")
    assert assistant[2] == {"interrupted": True}
    assert outcomes == ["error"]
    backend.serve(plan)
    with pytest.raises(TutorFailure) as failure:
        tutor.run_tutor(question)
    assert failure.value.status == "tool_limit"
    assert WRITE not in failure.value.calls.executions
