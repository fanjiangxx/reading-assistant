"""指标层单测：纯逻辑，不调模型、不连库。

覆盖：provider usage 取值、p50/p95、成本按环境变量、请求结果三态、
LangChain 回调记账（Tutor 路径）。
"""

import json
import os

import pytest

import metrics


class _Usage:
    def __init__(self, prompt_tokens=0, completion_tokens=0):
        self.prompt_tokens = prompt_tokens
        self.completion_tokens = completion_tokens


class _Chunk:
    def __init__(self, usage=None):
        self.usage = usage


class _Gen:
    def __init__(self, message):
        self.message = message


class _LLMResult:
    def __init__(self, llm_output=None, generations=None):
        self.llm_output = llm_output or {}
        self.generations = generations or []


@pytest.fixture(autouse=True)
def _clean():
    metrics.reset()
    for k in ("FINRAG_PRICE_INPUT_PER_M", "FINRAG_PRICE_OUTPUT_PER_M"):
        os.environ.pop(k, None)
    yield
    metrics.reset()


def test_usage_from_obj_reads_provider_numbers():
    assert metrics.usage_from_obj(_Usage(5000, 700)) == {
        "input_tokens": 5000,
        "output_tokens": 700,
        "total_tokens": 5700,
    }


def test_usage_missing_or_zero_is_none():
    assert metrics.usage_from_obj(None) is None
    assert metrics.usage_from_obj(_Usage(0, 0)) is None
    assert metrics.extract_usage(_Chunk(None)) is None


def test_extract_usage_from_chunk():
    assert metrics.extract_usage(_Chunk(_Usage(10, 20)))["total_tokens"] == 30


def test_record_and_snapshot_totals():
    metrics.record_llm_call(
        model="m1",
        usage={"input_tokens": 100, "output_tokens": 10, "total_tokens": 110},
        ttft_ms=500,
        total_ms=2000,
    )
    metrics.record_llm_call(
        model="m1",
        usage={"input_tokens": 300, "output_tokens": 30, "total_tokens": 330},
        ttft_ms=1500,
        total_ms=6000,
    )
    metrics.record_request(
        endpoint="ask", first_token_ms=1200, total_ms=7000, outcome="ok"
    )
    metrics.record_request(
        endpoint="ask", first_token_ms=None, total_ms=4000, outcome="aborted"
    )

    snap = metrics.snapshot()
    assert snap["llm"]["calls"] == 2
    assert snap["llm"]["input_tokens"] == 400
    assert snap["llm"]["output_tokens"] == 40
    assert snap["llm"]["avg_input_tokens"] == 200
    assert snap["llm"]["ttft_ms"]["p50"] == 1000
    assert snap["requests"]["count"] == 2
    assert snap["requests"]["outcomes"] == {"ok": 1, "aborted": 1}
    assert snap["requests"]["endpoints"] == {"ask": 2}


def test_cost_is_unknown_when_prices_unset():
    metrics.record_llm_call(
        model="m",
        usage={"input_tokens": 1_000_000, "output_tokens": 1_000_000},
        ttft_ms=1,
        total_ms=10,
    )
    snap = metrics.snapshot()
    assert snap["llm"]["cost_usd"] is None
    assert snap["pricing"]["configured"] is False


def test_cost_uses_env_prices(monkeypatch):
    monkeypatch.setenv("FINRAG_PRICE_INPUT_PER_M", "2")
    monkeypatch.setenv("FINRAG_PRICE_OUTPUT_PER_M", "8")
    metrics.record_llm_call(
        model="m",
        usage={"input_tokens": 1_000_000, "output_tokens": 500_000},
        ttft_ms=1,
        total_ms=10,
    )
    snap = metrics.snapshot()
    # 1M × 2/1M + 0.5M × 8/1M = 6
    assert snap["llm"]["cost_usd"] == 6
    assert snap["pricing"]["configured"] is True


def test_percentile_handles_single_and_empty():
    assert metrics._pct([], 50) is None
    assert metrics._pct([42.0], 95) == 42.0


def test_snapshot_is_json_safe_and_has_no_free_text():
    metrics.record_request(endpoint="ask", first_token_ms=None, total_ms=1.5)
    snap = metrics.snapshot()
    json.dumps(snap)
    assert "boundary" not in snap
    assert "note" not in snap["pricing"]


def test_usage_from_langchain_reads_llm_output():
    result = _LLMResult(
        llm_output={"model_name": "m-x", "token_usage": {"prompt_tokens": 7, "completion_tokens": 3}}
    )
    usage, model = metrics.usage_from_langchain(result)
    assert usage == {"input_tokens": 7, "output_tokens": 3, "total_tokens": 10}
    assert model == "m-x"


def test_usage_from_langchain_falls_back_to_message_metadata():
    message = type(
        "_M",
        (),
        {
            "usage_metadata": {"input_tokens": 5, "output_tokens": 2},
            "response_metadata": {"model_name": "m-y"},
        },
    )()
    result = _LLMResult(generations=[[_Gen(message)]])
    usage, model = metrics.usage_from_langchain(result)
    assert usage["total_tokens"] == 7
    assert model == "m-y"


def test_langchain_callback_records_call():
    pytest.importorskip("langchain_core.callbacks")
    callbacks = metrics.usage_callback()
    assert callbacks, "应返回一个 LangChain 回调"
    handler = callbacks[0]
    handler.on_llm_start({}, ["hi"], run_id="r1")
    handler.on_llm_end(
        _LLMResult(llm_output={"token_usage": {"prompt_tokens": 11, "completion_tokens": 4}}),
        run_id="r1",
    )
    snap = metrics.snapshot()
    assert snap["llm"]["calls"] == 1
    assert snap["llm"]["total_tokens"] == 15