"""A retrieved page does not repair an unrelated citation."""
import pytest

from eval import run_tutor_eval as basic
from eval import run_tutor_hard as hard
from tests.test_eval_entry_guards import CASE, HIT, answer
from tests.test_eval_verdict_guards import assess

GOOD = {"correct": 1, "faithful": 1, "complete": 1, "verdict": "pass"}


@pytest.mark.parametrize("runner", [basic, hard])
@pytest.mark.parametrize("tag", ["[b p.1]", "[a p.2]", "[unknown p.1]", "[a p.1] [b p.1]", ""])
def test_wrong_citation_cannot_borrow_a_retrieved_page(monkeypatch, runner, tag):
    reply = answer("8元 " + tag, hits=[HIT, dict(HIT, id="b", doc_id="B")])
    row = assess(monkeypatch, runner, dict(CASE, require_citation=True), reply, GOOD)
    assert row["location_status"] == "matched"
    assert not row.get("strict_ok")
    assert row.get("verdict") != "pass"
    assert row["citation_status"] not in {"matched", "exempt"}


@pytest.mark.parametrize("runner", [basic, hard])
def test_valid_reference(monkeypatch, runner):
    row = assess(monkeypatch, runner, dict(CASE, require_citation=True), answer("8元 [a p. 1]"), GOOD)
    assert row["citation_status"] == "matched"
    assert row.get("strict_ok") or row.get("verdict") == "pass"


@pytest.mark.parametrize("change", [dict(complete=0), dict(verdict="review"), dict(error="timeout")])
def test_unresolved_semantics_never_pass(monkeypatch, change):
    row = assess(monkeypatch, hard, CASE, answer("8元 [a p.1]"), dict(GOOD, **change))
    assert row["verdict"] == "review"


@pytest.mark.parametrize("runner", [basic, hard])
@pytest.mark.parametrize("text", ["书库中写明 8元", "8元 [无法确认 p.1]", "无法回答 [x p.6]"])
def test_refusal_does_not_exempt_false_statements_or_bad_references(monkeypatch, runner, text):
    row = assess(monkeypatch, runner, dict(CASE, type="refuse", gold_pages=[]), answer(text), GOOD)
    assert not row.get("strict_ok")
    assert row.get("verdict") != "pass"


@pytest.mark.parametrize("runner", [basic, hard])
def test_ambiguous_hit(monkeypatch, runner):
    row = assess(monkeypatch, runner, CASE, answer("8元 [a p.1]", hits=[dict(HIT, ambiguous=True)]), GOOD)
    assert row["citation_status"] == "ambiguous"
    assert not row.get("strict_ok")
    assert row.get("verdict") != "pass"


def test_invalid_judge_and_truncated_input():
    assert "error" in hard.tutor_evidence.judge_result(dict(GOOD, verdict="unsupported"), "test")
    assert "error" in hard._judge("question", "x" * 3001, "reference", [])


@pytest.mark.parametrize("runner", [basic, hard])
@pytest.mark.parametrize("visible", [None, "x" * 360, "8元"])
def test_never_grade_against_unseen_tail(monkeypatch, runner, visible):
    import tutor_agent

    def stream(*args, **kwargs):
        yield dict(type="end", answer="8元 [a p.1]", calls=answer().calls,
                   hits=[dict(HIT, text="x" * 800 + "8元")],
                   windows=[] if visible is None else [dict(HIT, text=visible, provided=True)])

    monkeypatch.setattr(tutor_agent, "stream_tutor", stream)
    reply = tutor_agent.run_tutor("金额")
    row = assess(monkeypatch, runner, dict(CASE, require_citation=True), reply, GOOD)
    assert (row["strict_ok"] if runner is basic else row["verdict"] == "pass") == (visible == "8元")
    excerpts = row["cited_windows" if runner is basic else "judge_evidence"]
    assert [h["text"] for h in excerpts] == ([visible] if visible else [])


def test_report_preserves_the_exact_limits_used_by_judge():
    excerpts = hard.tutor_evidence.judge_context(
        [dict(HIT, page=p, text="x" * 1600) for p in range(1, 9)], "A", [8])
    assert [len(h["text"]) for h in excerpts] == [1400] + [320] * 5
    assert excerpts[0]["page"] == 8


@pytest.mark.parametrize(("tag", "required", "compatible"), [
    ("A_001 p.1", False, True), ("A_001 p.1", True, False),
    ("A_001 p.2", False, False), ("B_001 p.1", False, False),
])
def test_page_only_legacy_result_cannot_certify_a_chunk(monkeypatch, tag, required, compatible):
    reply = answer(f"8元 [{tag}]", hits=[dict(doc_id="A", page=1)])
    row = assess(monkeypatch, basic, dict(CASE, require_citation=required), reply, GOOD)
    assert row["strict_ok"] is compatible
    assert (row["citation_status"] == "unmeasured") is compatible
    assert row["cited_windows"] == []


@pytest.mark.parametrize(("tag", "other"), [
    ("A_001 p.2", dict(doc_id="A", page=2)), ("A_B_001 p.1", dict(doc_id="A_B", page=1))
])
@pytest.mark.parametrize("runner", [basic, hard])
def test_legacy_cannot_borrow_a_gold_page_or_share_a_prefix(monkeypatch, runner, tag, other):
    reply = answer(f"8元 [{tag}]", hits=[dict(doc_id="A", page=1), other])
    row = assess(monkeypatch, runner, CASE, reply, GOOD)
    assert row["citation_status"] != "unmeasured"
    assert not row.get("strict_ok")
    assert row.get("verdict") != "pass"
