"""请求级指标：token 用量、首字延迟（TTFT）、成本估算，供 `/stats` 输出。

字段命名对齐 OpenTelemetry GenAI 语义约定（`gen_ai.usage.input_tokens` /
`output_tokens`）与 LangSmith 的 `usage_metadata`。

实现要点：
- token 只取 provider 回传的 usage（`prompt_tokens` / `completion_tokens`），不估算；
- `/ask` 走 `gateway.chat`，由该函数在流结束时记录；
- Tutor 走 LangChain agent，用 `UsageCallback`（`on_llm_end`）记录；
- 数据保存在进程内环形队列，容量 200 条，进程重启即清空；
- 记录字段只含端点、耗时、token、模型名与结果状态，不含问题与回答正文。
"""

from __future__ import annotations

import os
import threading
import time
from collections import Counter, deque

_WINDOW = 200
_lock = threading.Lock()
_llm_calls: deque[dict] = deque(maxlen=_WINDOW)
_requests: deque[dict] = deque(maxlen=_WINDOW)

OUTCOMES = ("ok", "error", "aborted")


def _num(name: str, default: float = 0.0) -> float:
    raw = os.environ.get(name)
    if raw is None or not str(raw).strip():
        return default
    try:
        return float(str(raw).strip())
    except ValueError:
        return default


def price_input_per_m() -> float:
    return _num("FINRAG_PRICE_INPUT_PER_M", 0.0)


def price_output_per_m() -> float:
    return _num("FINRAG_PRICE_OUTPUT_PER_M", 0.0)


def usage_from_obj(usage) -> dict | None:
    """把 provider 的 usage 对象（OpenAI 风格）转成字段字典；无数据返回 None。"""
    if usage is None:
        return None

    def g(key: str) -> int:
        try:
            return int(getattr(usage, key, 0) or 0)
        except (TypeError, ValueError):
            return 0

    inp, out = g("prompt_tokens"), g("completion_tokens")
    if not inp and not out:
        return None
    return {"input_tokens": inp, "output_tokens": out, "total_tokens": inp + out}


def extract_usage(chunk) -> dict | None:
    """从流式 chunk 取 usage；取不到返回 None。"""
    return usage_from_obj(getattr(chunk, "usage", None))


def usage_from_langchain(response) -> tuple[dict | None, str]:
    """从 LangChain 的 LLMResult 取 usage 与模型名。

    优先 `llm_output["token_usage"]`（ChatOpenAI 会填），
    退回最后一条 AIMessage 的 `usage_metadata`。
    """
    model = ""
    llm_output = getattr(response, "llm_output", None) or {}
    if isinstance(llm_output, dict):
        model = str(llm_output.get("model_name") or llm_output.get("model") or "")
        token_usage = llm_output.get("token_usage") or {}
        if isinstance(token_usage, dict) and token_usage:
            inp = int(token_usage.get("prompt_tokens") or 0)
            out = int(token_usage.get("completion_tokens") or 0)
            if inp or out:
                return (
                    {
                        "input_tokens": inp,
                        "output_tokens": out,
                        "total_tokens": inp + out,
                    },
                    model,
                )
    for generations in getattr(response, "generations", None) or []:
        for gen in generations:
            message = getattr(gen, "message", None)
            meta = getattr(message, "usage_metadata", None) or {}
            if isinstance(meta, dict) and meta:
                inp = int(meta.get("input_tokens") or 0)
                out = int(meta.get("output_tokens") or 0)
                if inp or out:
                    return (
                        {
                            "input_tokens": inp,
                            "output_tokens": out,
                            "total_tokens": inp + out,
                        },
                        str(getattr(message, "response_metadata", {}).get("model_name") or model),
                    )
    return None, model


def cost_usd(input_tokens: int, output_tokens: int) -> float:
    return (
        input_tokens / 1_000_000 * price_input_per_m()
        + output_tokens / 1_000_000 * price_output_per_m()
    )


def record_llm_call(
    *, model: str, usage: dict, ttft_ms: float | None, total_ms: float
) -> None:
    """记录一次模型调用。"""
    try:
        item = {
            "model": model,
            "input_tokens": int(usage.get("input_tokens") or 0),
            "output_tokens": int(usage.get("output_tokens") or 0),
            "total_tokens": int(usage.get("total_tokens") or 0),
            "ttft_ms": None if ttft_ms is None else round(float(ttft_ms), 1),
            "total_ms": round(float(total_ms), 1),
        }
        item["cost_usd"] = round(
            cost_usd(item["input_tokens"], item["output_tokens"]), 6
        )
        with _lock:
            _llm_calls.append(item)
    except Exception:  # noqa: BLE001 — 指标失败不能影响问答
        pass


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

    in_tokens = sum(x["input_tokens"] for x in llm)
    out_tokens = sum(x["output_tokens"] for x in llm)
    cost = sum(x["cost_usd"] for x in llm)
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
            "input_tokens": in_tokens,
            "output_tokens": out_tokens,
            "total_tokens": in_tokens + out_tokens,
            "avg_input_tokens": round(in_tokens / len(llm), 1) if llm else 0,
            "avg_output_tokens": round(out_tokens / len(llm), 1) if llm else 0,
            "cost_usd": round(cost, 6),
            "avg_cost_usd": round(cost / len(llm), 6) if llm else 0,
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
            "input_per_m": price_input_per_m(),
            "output_per_m": price_output_per_m(),
            "configured": bool(price_input_per_m() or price_output_per_m()),
        },
        "recent_llm": llm[-5:],
        "recent_requests": reqs[-5:],
    }


def usage_callback(*, custom: bool = False) -> list:
    """返回可直接放进 LangChain `config["callbacks"]` 的回调列表。

    Tutor 走 `create_agent` + `graph.stream`，不经过 `gateway.chat`；
    这里用 `on_llm_end` 记账，保证 `/stats` 能看到 Tutor 的 token 用量。
    未安装 langchain-core 时返回空列表。
    """
    try:
        from langchain_core.callbacks import BaseCallbackHandler
    except Exception:  # noqa: BLE001
        return []

    started: dict[str, float] = {}

    class _UsageHandler(BaseCallbackHandler):
        def on_llm_start(self, serialized, prompts, *, run_id=None, **kwargs):
            started[str(run_id)] = time.perf_counter()

        def on_llm_end(self, response, *, run_id=None, **kwargs):
            begin = started.pop(str(run_id), None)
            usage, model = usage_from_langchain(response)
            if not usage:
                return
            elapsed_ms = (time.perf_counter() - begin) * 1000 if begin else 0.0
            record_llm_call(
                model="custom" if custom else model or (os.environ.get("FINRAG_MODEL") or ""),
                usage=usage,
                ttft_ms=None,
                total_ms=elapsed_ms,
            )

        def on_llm_error(self, error, *, run_id=None, **kwargs):
            started.pop(str(run_id), None)

    return [_UsageHandler()]
