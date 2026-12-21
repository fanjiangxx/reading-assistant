from unittest.mock import patch

import pytest

from eval.reader_report import ranking, summarize
from eval.run_reader_trials import MODES, PARENTS, cases, run


def _answers():
    return [
        dict(case=c.name, mode=m, model="mock", parent=PARENTS.get(c.name), calls=1, tokens=12,
             first_ms=1, elapsed_ms=2, shown=list(c.required), cited=list(c.required), citation_errors=[],
             answer="事实" + "".join(f"[{h['id']} p.{h['page']}]" for h in c.rows if h["id"] in c.required))
        for c in cases() for m in MODES
    ]


def test_follow_up_uses_own_answer_and_skips_missing_parent():
    def plain(case, *, history):
        if case.name == "pair":
            assert history is None
            return dict(answer="first")
        assert history[0]["role"] == "user"
        assert history[1] == dict(role="assistant", content="first")
        return dict(answer="second")

    with patch("eval.run_search_trials.single", side_effect=plain), patch(
        "eval.run_search_trials.agent_search", return_value=dict(error="empty")
    ) as agent:
        answers = {(r["case"], r["mode"]): r for r in run("mock", only="ticket")}
    assert len(answers) == 4
    assert agent.call_count == 1
    assert answers["ticket", "agent"]["error"] == "missing_parent"
    assert answers["ticket", "single"]["answer"] == "second"


def test_code_literals_are_not_product_citations():
    rows = _answers()
    rows[0]["answer"] = "`" + rows[0]["answer"] + "`"
    result = summarize(rows)
    assert result["paired"] == 18
    assert result["agent"]["cited_complete"] == 16
    assert result["single"]["shown_complete"] == result["single"]["raw_cited_complete"] == 16
    assert result["single"]["cited_complete"] == 15
    assert result["single"]["citation_disagreements"] == ["one"]


def test_failed_rows_count_toward_cost_but_not_paired_latency():
    rows = _answers()
    rows[0].update(error="length", calls=3, tokens=None)
    result = summarize(rows)
    assert result["paired"] == result["single"]["answered"] == 17
    assert result["single"]["tokens"] is None
    assert result["single"]["calls"] == 20
    assert result["single"]["shown_complete"] == 15


@pytest.mark.parametrize("update", [
    dict(model="other"), dict(parent="other"), dict(first_ms=3), dict(shown=["unknown"]), dict(cited=[]),
])
def test_inconsistent_rows_rejected(update):
    rows = _answers()
    rows[0].update(update)
    with pytest.raises(ValueError, match="one model|parent|timing|source|trace"):
        summarize(rows)


def test_no_incomplete_or_duplicate_runs():
    rows = _answers()
    for bad in (rows[:-1], rows + rows[:1]):
        with pytest.raises(ValueError, match="incomplete|duplicate"):
            summarize(bad)
    next(row for row in rows if row["case"] == "open").update(error="empty")
    with pytest.raises(ValueError, match="parent"):
        summarize(rows)


def test_ranking_uses_same_documents_and_cutoff():
    rows = [
        dict(case=c.name, mode=m, k=3, align_dates=True, required=c.required, found=list(c.required))
        for c in cases() for m in ("bm25", "vector", "rrf", "rrf_rerank")
    ]
    assert ranking(rows)["rrf"] == 16
    for changes in (dict(k=4), dict(found=["other"]), dict(found=rows[0]["found"] * 2)):
        with pytest.raises(ValueError, match="setup|source|duplicate"):
            ranking([dict(rows[0], **changes), *rows[1:]])
