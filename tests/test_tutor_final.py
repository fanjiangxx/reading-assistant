"""Exercise the product graph, including real tool dispatch, without network or user data."""
from types import SimpleNamespace

import pytest
from langchain_core.messages import HumanMessage, ToolMessage

import tutor_agent as agent
from tests.test_output_limit import ask, history, text_stream, tool_stream
from tests.test_output_limit import lab as lab
from tests.test_tutor_calls import LocalModel
from tutor_budget import TutorFailure

SEARCH = "search_book"
HIT = dict(doc_id="D", page=1, id="part", text="句一\n句二" + "甲" * 400 + "隐藏尾部")


class Inspect(LocalModel):
    inputs: list = []

    def _generate(self, messages, **kwargs):
        self.inputs.append(messages)
        return super()._generate(messages, **kwargs)


@pytest.fixture
def graph(monkeypatch):
    state = SimpleNamespace(rows=[HIT], searches=[], saves=[])
    monkeypatch.setattr(agent, "load_chunks", lambda: state.rows)
    monkeypatch.setattr(agent, "ensure_indexed", lambda _: None)
    monkeypatch.setattr(agent, "ensure_bm25", lambda _: None)
    monkeypatch.setattr(agent, "list_saved_notes", lambda **kw: [])
    monkeypatch.setattr(agent, "persist_note", lambda *a, **kw: state.saves.append(a) or dict(id="x", title="t", path="x"))

    def search(query, k, doc_ids):
        state.searches.append(query)
        return state.rows[:k]

    monkeypatch.setattr(agent, "retrieve", search)

    def run(plan, *, question="内容是什么", scope="D", prefix="回答", **kw):
        state.model = Inspect(plan=plan, prefix=prefix)
        monkeypatch.setattr(agent, "_llm", lambda: state.model)
        monkeypatch.setenv("FINRAG_TUTOR_MAX_ROUNDS", str(len(plan)))
        return agent.run_tutor(question, doc_id=scope, **kw)

    state.run = run
    return state


def test_final_answer_uses_distinct_returned_windows_and_preserves_evidence(graph):
    result = graph.run([[SEARCH], [SEARCH, SEARCH], []])
    assert len(graph.searches) == 3
    assert result.calls.model_calls == 3
    assert any(isinstance(m, ToolMessage) for m in graph.model.inputs[1])
    final = graph.model.inputs[-1]
    assert not any(isinstance(m, ToolMessage) for m in final)
    q, = [m.content for m in final if isinstance(m, HumanMessage)]
    assert "内容是什么" in q
    assert q.count("[part p.1]") == 1
    assert "句一 句二" in q
    assert "隐藏尾部" not in q
    assert result.calls.final_context == {"returned": 3, "kept": 1, "removed": 2}
    assert len(result.windows) == 1
    assert result.windows[0]["end"] == 360
    assert result.calls.first_answer_ms is not None


@pytest.mark.parametrize("kwargs", [
    {"history": [{"role": "user", "content": "先前的问题"}]}, {"mode": "quiz"},
    {"scope": None}, {"question": "请把这段内容保存为笔记"},
])
def test_excluded_turns_keep_original_transcript(graph, kwargs):
    result = graph.run([[SEARCH], []], **kwargs)
    assert any(isinstance(m, ToolMessage) for m in graph.model.inputs[-1])
    assert result.calls.final_context is None
    assert not graph.saves


@pytest.mark.parametrize("extra", ["open_passage", "list_notes", "save_note"])
def test_mixed_tools_do_not_replay_or_discard_results(graph, extra):
    q = "请把这段内容保存为笔记" if extra == "save_note" else "问题"
    result = graph.run([[SEARCH], [extra], []], question=q)
    assert result.calls.final_context is None
    assert len(graph.saves) == int(extra == "save_note")
    assert extra in result.calls.results


def test_empty_search_does_not_manufacture_evidence(graph):
    graph.rows = []
    result = graph.run([[SEARCH], []])
    assert not result.windows
    assert result.calls.final_context is None


@pytest.mark.parametrize("last", [[SEARCH], ["save_note"]])
def test_unexpected_final_tool_request_cannot_execute(graph, last):
    with pytest.raises(TutorFailure):
        graph.run([[SEARCH], last])
    assert len(graph.searches) == 1
    assert not graph.saves


@pytest.mark.parametrize("prefix", ["<tool_call>", "<｜DSML｜invoke>", "<TOOL_CALL>", "<tool_calls>", "<｜tool▁calls▁begin｜>"])
def test_reserved_tool_markup_never_reaches_reader(graph, prefix):
    with pytest.raises(TutorFailure, match="本轮问答出错"):
        graph.run([[SEARCH], []], prefix=prefix)


def test_regular_answer_before_limit_preserves_original_tools(graph):
    result = graph.run([[SEARCH], [], []])
    assert result.calls.model_calls == 2
    assert result.calls.final_context is None
    assert any(isinstance(m, ToolMessage) for m in graph.model.inputs[-1])


def test_last_lookup_is_visible_when_it_is_the_first_time_a_source_appears(graph, monkeypatch):
    extra = dict(HIT, id="detail", page=2, text="只有最后一次检索才出现")
    graph.rows.append(extra)
    sequence = iter([[HIT], [extra]])
    monkeypatch.setattr(agent, "retrieve", lambda *a, **kw: next(sequence))
    result = graph.run([[SEARCH], [SEARCH], []])
    assert {h["id"] for h in result.windows} == {"part", "detail"}
    assert "只有最后一次检索才出现" in result.answer
    assert result.calls.final_context["removed"] == 0


def test_different_sources_with_same_text_retain_distinct_citations(graph):
    graph.rows.append(dict(HIT, id="other", page=2))
    result = graph.run([[SEARCH], []])
    assert result.calls.final_context["kept"] == 2
    assert "[other p.2]" in result.answer
    assert "[part p.1]" in result.answer


@pytest.mark.parametrize("variant", [dict(page=2), dict(doc_id="other"), dict(text="新版"), dict(ambiguous=True)])
def test_ambiguous_or_changed_windows_never_merge(variant):
    from tutor_evidence import final_request

    messages = [ToolMessage(name=SEARCH, content=k, tool_call_id=k) for k in ("a", "b")]
    req = SimpleNamespace(messages=messages)
    clean, shown = final_request(req, "q", {"a": [HIT], "b": [dict(HIT, **variant)]})
    assert clean is req
    assert not shown


def test_budget_pair_changes_order_across_repeats():
    from eval.run_search_trials import plan

    rows = [(i, method) for i, case, method in plan(2, budget_pair=True) if case.name == "one"]
    assert rows == [(1, "agent"), (1, "reserved"), (2, "reserved"), (2, "agent")]


def test_default_model_limit_reserves_only_the_twelfth_call(graph):
    result = graph.run([[SEARCH]] * 11 + [[]])
    assert result.calls.model_calls == 12
    assert result.calls.final_context == {"returned": 11, "kept": 1, "removed": 10}
    assert all(any(isinstance(m, ToolMessage) for m in batch) for batch in graph.model.inputs[1:-1])


@pytest.mark.parametrize("marker", ["<tool_ca", "<｜DSML", '<invoke name="save_note">', "<TOOL_CALL>"])
def test_last_search_does_not_release_truncated_tool_protocol(lab, monkeypatch, marker):
    monkeypatch.setenv("FINRAG_TUTOR_MAX_ROUNDS", "2")
    lab.plan = [tool_stream(), text_stream(marker, "length")]
    events = ask(lab, "/tutor")
    assert events[-1] == ("done", "error")
    assert lab.actions == [SEARCH]
    assert len(lab.bodies) == 2
    assert not lab.bodies[1].get("tools")
    assert marker not in "".join(v for k, v in events if k in ("token", "replace"))
    assert marker not in history(lab)[-1]["content"]
