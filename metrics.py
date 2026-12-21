"""请求级指标：token 用量、首字延迟（TTFT）、成本估算，供 `/stats` 输出。

字段命名对齐 OpenTelemetry GenAI 语义约定（`gen_ai.usage.input_tokens` /
`output_tokens`）与 LangSmith 的 `usage_metadata`。

实现要点：
- token 只取 provider 回传的 usage（`prompt_tokens` / `completion_tokens`），不估算；
- 按每次 SDK 调用或直接 POST 记录，SDK 内部重试合并，不代表供应商扣费笔数；
- 导师每个模型 run 的结束或异常回调只入账一次；
- 数据保存在进程内环形队列，容量 200 条，进程重启即清空；
- 记录字段只含端点、耗时、token、模型名与结果状态，不含问题与回答正文。
"""

from __future__ import annotations

import asyncio
import math
import os
import threading
import time
from collections import Counter, deque
from dataclasses import dataclass, field

_WINDOW = 200
_lock = threading.Lock()
_llm_calls: deque[dict] = deque(maxlen=_WINDOW)
_requests: deque[dict] = deque(maxlen=_WINDOW)

OUTCOMES = ("ok", "error", "aborted")


def _rate(name: str) -> float | None:
    try:
        value = float(os.environ.get(name, ""))
    except ValueError:
        return None
    return value if math.isfinite(value) and value >= 0 else None


def price_input_per_m() -> float | None:
    return _rate("FINRAG_PRICE_INPUT_PER_M")


def price_output_per_m() -> float | None:
    return _rate("FINRAG_PRICE_OUTPUT_PER_M")


def _tokens(inp, out) -> dict | None:
    inp = inp if type(inp) is int and inp >= 0 else None
    out = out if type(out) is int and out >= 0 else None
    if not (inp or out):
        return None
    total = inp + out if inp is not None and out is not None else None
    return {"input_tokens": inp, "output_tokens": out, "total_tokens": total}


def _complete(usage):
    return usage if usage and usage["total_tokens"] is not None else None


def _get(obj, key):
    return obj.get(key) if isinstance(obj, dict) else getattr(obj, key, None)


def usage_from_obj(usage) -> dict | None:
    return _tokens(_get(usage, "prompt_tokens"), _get(usage, "completion_tokens"))


def extract_usage(chunk) -> dict | None:
    """从流式 chunk 取 usage；取不到返回 None。"""
    return _complete(usage_from_obj(_get(chunk, "usage")))


def _consistent_usage(raw, counts):
    total = _get(raw, "total_tokens")
    if total is not None and (type(total) is not int or not counts or total != counts["total_tokens"]):
        return None
    return _complete(counts)


def usage_from_langchain(response) -> tuple[dict | None, str]:
    output = _get(response, "llm_output")
    model = _get(output, "model_name") or _get(output, "model") or ""
    raw = _get(output, "token_usage")
    if raw is not None:
        return _consistent_usage(raw, usage_from_obj(raw)), model
    for generations in _get(response, "generations") or []:
        for gen in generations:
            message = _get(gen, "message")
            meta = _get(message, "usage_metadata")
            usage = _consistent_usage(meta, _tokens(_get(meta, "input_tokens"), _get(meta, "output_tokens")))
            if usage:
                return usage, _get(_get(message, "response_metadata"), "model_name") or model
    return None, model


def cost_usd(input_tokens: int, output_tokens: int) -> float | None:
    inp, out = price_input_per_m(), price_output_per_m()
    if inp is None and out is None:
        return None
    if (input_tokens and inp is None) or (output_tokens and out is None):
        return None
    estimate = input_tokens / 1_000_000 * (inp or 0) + output_tokens / 1_000_000 * (out or 0)
    return estimate if math.isfinite(estimate) else None


def _cost_summary(reported: list[dict], calls: int) -> dict:
    priced = [x["cost_usd"] for x in reported if x["cost_usd"] is not None]
    subtotal = sum(priced)
    known = subtotal if priced and math.isfinite(subtotal) else None
    complete = known if len(priced) == calls else None
    return {
        "priced_calls": len(priced),
        "pricing_missing": len(reported) - len(priced),
        "cost_partial": known is not None and len(priced) < calls,
        "reported_cost_usd": known,
        "cost_usd": complete,
        "avg_cost_usd": complete / calls if complete is not None else None,
    }


def _append_call(*, model, usage, ttft_ms, total_ms, stage, outcome):
    inp = usage["input_tokens"] if usage else None
    out = usage["output_tokens"] if usage else None
    item = {
        "model": model, "stage": stage, "outcome": outcome,
        "usage_reported": usage is not None,
        "input_tokens": inp, "output_tokens": out,
        "total_tokens": inp + out if usage else None,
        "cost_usd": cost_usd(inp, out) if usage else None,
        "ttft_ms": None if ttft_ms is None else round(float(ttft_ms), 1),
        "total_ms": round(float(total_ms), 1),
    }
    with _lock:
        _llm_calls.append(item)


def record_llm_call(
    *, model: str, usage: dict, ttft_ms: float | None, total_ms: float,
    stage: str = "generation", outcome: str = "ok",
) -> None:
    """Compatibility hook for completed usage reports."""
    try:
        _append_call(model=model, usage=usage, ttft_ms=ttft_ms, total_ms=total_ms,
                     stage=stage, outcome=outcome)
    except Exception:
        pass


@dataclass
class ModelCall:
    stage: str
    model: str
    started: float = field(default_factory=time.perf_counter)
    usage: dict | None = None
    ttft_ms: float | None = None
    outcome: str = "ok"

    def __enter__(self):
        return self

    def observe(self, response) -> None:
        self.usage = extract_usage(response) or self.usage
        choices = _get(response, "choices")
        if isinstance(choices, list) and choices:
            self.finish_reason(_get(choices[0], "finish_reason"))

    def finish_reason(self, reason) -> None:
        if reason == "length":
            self.outcome = "truncated"
        elif reason == "content_filter":
            self.outcome = "error"

    def finish(self, error=None) -> None:
        if isinstance(error, (GeneratorExit, asyncio.CancelledError)):
            self.outcome = "aborted"
        elif error is not None and self.outcome != "truncated":
            self.outcome = "error"
        writer = record_llm_call if self.usage else _append_call
        writer(model=self.model, usage=self.usage, ttft_ms=self.ttft_ms, stage=self.stage,
               total_ms=(time.perf_counter() - self.started) * 1000, outcome=self.outcome)

    def __exit__(self, exc_type, exc, tb):
        self.finish(exc)


def record_request(
    *,
    endpoint: str,
    first_token_ms: float | None,
    total_ms: float,
    outcome: str = "ok",
) -> None:
    """记录一次网页请求。`outcome`：ok / error / aborted（客户端断开或点停止）。"""
    try:
        if outcome not in OUTCOMES:
            outcome = "error"
        with _lock:
            _requests.append(
                {
                    "endpoint": endpoint,
                    "first_token_ms": (
                        None
                        if first_token_ms is None
                        else round(float(first_token_ms), 1)
                    ),
                    "total_ms": round(float(total_ms), 1),
                    "outcome": outcome,
                }
            )
    except Exception:  # noqa: BLE001
        pass


def _pct(values: list[float], p: float) -> float | None:
    """线性插值分位数。"""
    if not values:
        return None
    ordered = sorted(values)
    if len(ordered) == 1:
        return round(ordered[0], 1)
    pos = (p / 100.0) * (len(ordered) - 1)
    lo = int(pos)
    hi = min(len(ordered) - 1, lo + 1)
    value = ordered[lo] + (ordered[hi] - ordered[lo]) * (pos - lo)
    return round(value, 1)


def reset() -> None:
    """清空窗口（单测用）。"""
    with _lock:
        _llm_calls.clear()
        _requests.clear()


def snapshot() -> dict:
    """当前进程的汇总：总量、p50/p95、最近 5 条。"""
    with _lock:
        llm = list(_llm_calls)
        reqs = list(_requests)

    reported = [x for x in llm if x["usage_reported"]]
    known = len(reported)
    missing = len(llm) - known
    in_tokens = sum(x["input_tokens"] for x in reported)
    out_tokens = sum(x["output_tokens"] for x in reported)
    inp_rate, out_rate = price_input_per_m(), price_output_per_m()
    ttft = [x["ttft_ms"] for x in llm if x["ttft_ms"] is not None]
    llm_total = [x["total_ms"] for x in llm]
    req_first = [x["first_token_ms"] for x in reqs if x["first_token_ms"] is not None]
    req_total = [x["total_ms"] for x in reqs]
    endpoints = Counter(x["endpoint"] for x in reqs)
    outcomes = Counter(x["outcome"] for x in reqs)

    return {
        "ok": True,
        "window": _WINDOW,
        "llm": {
            "calls": len(llm),
            "unit": "logical_call",
            "usage_reported": known,
            "usage_missing": missing,
            "stages": dict(Counter(x["stage"] for x in llm)),
            "outcomes": dict(Counter(x["outcome"] for x in llm)),
            **_cost_summary(reported, len(llm)),
            "input_tokens": in_tokens,
            "output_tokens": out_tokens,
            "total_tokens": in_tokens + out_tokens,
            "avg_input_tokens": round(in_tokens / known, 1) if known else 0,
            "avg_output_tokens": round(out_tokens / known, 1) if known else 0,
            "ttft_ms": {"p50": _pct(ttft, 50), "p95": _pct(ttft, 95)},
            "total_ms": {"p50": _pct(llm_total, 50), "p95": _pct(llm_total, 95)},
        },
        "requests": {
            "count": len(reqs),
            "endpoints": dict(endpoints),
            "outcomes": dict(outcomes),
            "first_token_ms": {"p50": _pct(req_first, 50), "p95": _pct(req_first, 95)},
            "total_ms": {"p50": _pct(req_total, 50), "p95": _pct(req_total, 95)},
        },
        "pricing": {
            "currency": "USD",
            "input_per_m": inp_rate,
            "output_per_m": out_rate,
            "configured": inp_rate is not None and out_rate is not None,
        },
        "recent_llm": llm[-5:],
        "recent_requests": reqs[-5:],
    }


def usage_callback(*, custom: bool = False, measurements: list | None = None) -> list:
    """Each model run owns one measurement, regardless of how many tools it requests."""
    try:
        from langchain_core.callbacks import BaseCallbackHandler
    except ImportError:
        return []

    from tutor_usage import TutorReports

    active: dict[str, tuple[ModelCall, TutorReports]] = {}
    model = "custom" if custom else os.getenv("FINRAG_TUTOR_MODEL") or os.getenv("FINRAG_MODEL") or "tutor"

    class _UsageHandler(BaseCallbackHandler):
        def on_llm_start(self, serialized, prompts, *, run_id=None, **kwargs):
            active[str(run_id)] = ModelCall("tutor", model), TutorReports()

        def on_chat_model_start(self, serialized, messages, *, run_id=None, **kwargs):
            active[str(run_id)] = ModelCall("tutor", model), TutorReports()

        def on_llm_new_token(self, token, *, chunk=None, run_id=None, **kwargs):
            if state := active.get(str(run_id)):
                state[1].observe(chunk)

        def _finish(self, run_id, response, error=None):
            state = active.pop(str(run_id), None)
            if state is None:
                return
            call, reports = state
            try:
                if reports.streamed:
                    call.usage = reports.usage()
                else:
                    call.usage, _ = usage_from_langchain(response)
                for batch in _get(response, "generations") or []:
                    for gen in batch:
                        meta = _get(_get(gen, "message"), "response_metadata")
                        info = _get(gen, "generation_info")
                        call.finish_reason(_get(info, "finish_reason") or _get(meta, "finish_reason"))
            finally:
                if measurements is not None:
                    measurements.append(dict(call.usage) if call.usage else None)
                call.finish(error)

        def on_llm_end(self, response, *, run_id=None, **kwargs):
            self._finish(run_id, response)

        def on_llm_error(self, error, *, run_id=None, **kwargs):
            self._finish(run_id, kwargs.get("response"), error)

    return [_UsageHandler()]
