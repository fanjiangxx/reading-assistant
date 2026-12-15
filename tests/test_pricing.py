"""Estimates at the /stats boundary with synthetic calls and no provider traffic."""

import pytest

import metrics
from tests import test_answer_evidence as graph
from tests import test_output_limit as wire

lab = graph.lab
desk = graph.desk
IN, OUT = "FINRAG_PRICE_INPUT_PER_M", "FINRAG_PRICE_OUTPUT_PER_M"
RECORD = metrics.record_llm_call
REQUEST = metrics.record_request


@pytest.fixture
def ledger(desk, monkeypatch):
    monkeypatch.delenv(IN, raising=False)
    monkeypatch.delenv(OUT, raising=False)
    monkeypatch.setattr(metrics, "record_llm_call", RECORD)
    monkeypatch.setattr(metrics, "record_request", REQUEST)
    metrics.reset()
    yield desk
    metrics.reset()


def stats(ledger):
    response = ledger.client.get("/stats")
    assert response.status_code == 200
    assert response.json() == metrics.snapshot()
    return response.json()


@pytest.mark.parametrize(("inp", "out", "expected"), [
    (None, None, None), ("1", None, None), (None, "2", None),
    ("0", "0", 0), ("0", "2", 0.002048), ("1", "2", 0.002055),
])
def test_price_coverage_does_not_change_answer_or_usage(ledger, monkeypatch, inp, out, expected):
    for key, value in [(IN, inp), (OUT, out)]:
        if value is not None:
            monkeypatch.setenv(key, value)
    graph.graph(ledger, graph.first(ledger))
    snap = stats(ledger)
    assert graph.history(ledger)[-1]["content"] == graph.ANSWER
    assert len(ledger.bodies) == 1
    item = snap["llm"]
    assert item["calls"] == item["usage_reported"] == 1
    assert (item["input_tokens"], item["output_tokens"]) == (7, 1024)
    assert item["cost_usd"] == item["avg_cost_usd"] == item["reported_cost_usd"] == expected
    assert snap["recent_llm"][0]["cost_usd"] == expected
    assert snap["pricing"]["configured"] is (expected is not None)
    assert snap["pricing"]["input_per_m"] == (float(inp) if inp is not None else None)
    assert snap["pricing"]["output_per_m"] == (float(out) if out is not None else None)
    assert item["pricing_missing"] == int(expected is None)
    assert not item["cost_partial"]


@pytest.mark.parametrize("bad", ["", " ", "-2", "bad", "nan", "inf", "1e999"])
def test_invalid_rate_is_unknown_even_if_other_side_is_priced(ledger, monkeypatch, bad):
    monkeypatch.setenv(IN, bad)
    monkeypatch.setenv(OUT, "2")
    graph.graph(ledger, graph.first(ledger))
    snap = stats(ledger)
    assert not snap["pricing"]["configured"]
    assert snap["pricing"]["input_per_m"] is None
    assert snap["llm"]["cost_usd"] is None
    assert snap["llm"]["total_tokens"] == 1031


def test_coverage_uses_rates_when_sent_no_retroactive_repricing(ledger, monkeypatch):
    monkeypatch.setenv(IN, "1")
    metrics.record_llm_call(model="x", usage=dict(input_tokens=7, output_tokens=0), ttft_ms=1, total_ms=2)
    assert stats(ledger)["llm"]["cost_usd"] == 0.000007
    graph.graph(ledger, graph.first(ledger))
    monkeypatch.setenv(OUT, "2")
    item = stats(ledger)["llm"]
    assert item["calls"] == item["usage_reported"] == 2
    assert item["priced_calls"] == item["pricing_missing"] == 1
    assert item["cost_usd"] is item["avg_cost_usd"] is None
    assert item["cost_partial"]
    assert item["reported_cost_usd"] == 0.000007


def test_missing_and_partial_reports_are_not_free(ledger, monkeypatch):
    monkeypatch.setenv(IN, "1")
    monkeypatch.setenv(OUT, "2")
    with metrics.ModelCall("rewrite", "demo"):
        pass
    assert stats(ledger)["llm"]["reported_cost_usd"] is None
    graph.graph(ledger, graph.first(ledger))
    item = stats(ledger)["llm"]
    assert item["cost_usd"] is item["avg_cost_usd"] is None
    assert item["reported_cost_usd"] == 0.002055
    assert item["cost_partial"]
    assert item["total_tokens"] == 1031
    assert item["usage_missing"] == item["priced_calls"] == 1
    assert item["pricing_missing"] == 0


@pytest.mark.parametrize("priced", [False, True])
def test_tutor_replayed_terminal_report_is_priced_at_most_once(ledger, monkeypatch, priced):
    if priced:
        monkeypatch.setenv(IN, "1")
        monkeypatch.setenv(OUT, "2")
    ledger.plan.append(wire.text_stream(graph.ANSWER, "stop") + [wire.USAGE])
    response = ledger.client.get("/tutor", params=dict(problem=wire.QUESTION, session_id=ledger.sid))
    assert graph.events(response)[-1] == ("done", "ok")
    item = stats(ledger)["llm"]
    assert item["calls"] == item["usage_reported"] == 1
    assert item["total_tokens"] == 1031
    assert item["cost_usd"] == (0.002055 if priced else None)


def test_exception_without_usage_is_unpriced_even_with_explicit_zero_rates(ledger, monkeypatch):
    monkeypatch.setenv(IN, "0")
    monkeypatch.setenv(OUT, "0")
    with pytest.raises(TimeoutError), metrics.ModelCall("vision", "demo"):
        raise TimeoutError
    snap = stats(ledger)
    assert snap["pricing"]["configured"]
    assert snap["llm"]["calls"] == snap["llm"]["usage_missing"] == 1
    assert not snap["llm"]["priced_calls"]
    assert snap["recent_llm"][0]["outcome"] == "error"
    assert snap["llm"]["cost_usd"] is snap["llm"]["reported_cost_usd"] is None
