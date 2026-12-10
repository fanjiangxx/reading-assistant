"""指标层单测：只测纯逻辑，不调模型、不连库。

盯三件事：
1. token 只认 provider 给的 usage，取不到就是 None（不猜、不造假）；
2. p50/p95 与平均值的算法；
3. 成本按环境变量算，没配价格就是 0（不编一个假价钱出来）。
"""

import pytest

import metrics


class _Usage:
    def __init__(self, prompt_tokens=0, completion_tokens=0):
        self.prompt_tokens = prompt_tokens
        self.completion_tokens = completion_tokens


class _Chunk:
    def __init__(self, usage=None):
        self.usage = usage


@pytest.fixture(autouse=True)
def _clean():
    metrics.reset()
    for k in ("FINRAG_PRICE_INPUT_PER_M", "FINRAG_PRICE_OUTPUT_PER_M"):
        if k in __import__("os").environ:
            del __import__("os").environ[k]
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
        model="m1", usage={"input_tokens": 100, "output_tokens": 10, "total_tokens": 110},
        ttft_ms=500, total_ms=2000,
    )
    metrics.record_llm_call(
        model="m1", usage={"input_tokens": 300, "output_tokens": 30, "total_tokens": 330},
        ttft_ms=1500, total_ms=6000,
    )
    metrics.record_request(endpoint="ask", first_token_ms=1200, total_ms=7000, ok=True)
    metrics.record_request(endpoint="ask", first_token_ms=800, total_ms=4000, ok=False)

    snap = metrics.snapshot()
    assert snap["llm"]["calls"] == 2
    assert snap["llm"]["input_tokens"] == 400
    assert snap["llm"]["output_tokens"] == 40
    assert snap["llm"]["avg_input_tokens"] == 200
    assert snap["llm"]["ttft_ms"]["p50"] == 1000
    assert snap["requests"]["count"] == 2
    assert snap["requests"]["failed"] == 1
    assert snap["requests"]["endpoints"] == {"ask": 2}
    assert snap["boundary"].startswith("进程内环形窗口")


def test_cost_is_zero_when_prices_unset():
    metrics.record_llm_call(
        model="m", usage={"input_tokens": 1_000_000, "output_tokens": 1_000_000},
        ttft_ms=1, total_ms=10,
    )
    snap = metrics.snapshot()
    assert snap["llm"]["cost_usd"] == 0
    assert snap["pricing"]["input_per_m"] == 0


def test_cost_uses_env_prices(monkeypatch):
    monkeypatch.setenv("FINRAG_PRICE_INPUT_PER_M", "2")
    monkeypatch.setenv("FINRAG_PRICE_OUTPUT_PER_M", "8")
    metrics.record_llm_call(
        model="m", usage={"input_tokens": 1_000_000, "output_tokens": 500_000},
        ttft_ms=1, total_ms=10,
    )
    snap = metrics.snapshot()
    # 1M×2/1M + 0.5M×8/1M = 2 + 4 = 6
    assert snap["llm"]["cost_usd"] == 6
    assert snap["llm"]["avg_cost_usd"] == 6


def test_percentile_handles_single_and_empty():
    assert metrics._pct([], 50) is None
    assert metrics._pct([42.0], 95) == 42.0


def test_snapshot_is_json_safe():
    import json

    metrics.record_request(endpoint="ask", first_token_ms=None, total_ms=1.5, ok=True)
    json.dumps(metrics.snapshot())  # 不抛异常即可