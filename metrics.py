"""请求级指标：token 用量、首字延迟（TTFT）、成本估算，供 `/stats` 展示。

字段命名对齐 OpenTelemetry GenAI 语义约定与 LangSmith 的 `usage_metadata`：
`input_tokens` / `output_tokens` / `total_tokens`，延迟用毫秒。

三条约束：
1. **只记不报错**：任何指标异常都不能影响问答（调用方都包 try/except）。
2. **进程内环形缓冲**：不落库、不落盘，重启归零；多副本各记各的。这是 demo 的边界。
3. **不记问题原文**：只留端点、耗时、token 数与模型名，避免把用户内容写进统计。

价格从环境变量读（每百万 token，美元），默认 0 表示"不估算成本"，只显示 token。
"""

from __future__ import annotations

import os
import threading
from collections import Counter, deque

_WINDOW = 200
_lock = threading.Lock()
_llm_calls: deque[dict] = deque(maxlen=_WINDOW)
_requests: deque[dict] = deque(maxlen=_WINDOW)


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
    """把 provider 的 usage 对象（OpenAI 风格）转成字段字典。取不到就 None。"""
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
    """从流式 chunk 里取 usage。取不到就返回 None（不猜、不造假）。"""
    return usage_from_obj(getattr(chunk, "usage", None))


def cost_usd(input_tokens: int, output_tokens: int) -> float:
    return (
        input_tokens / 1_000_000 * price_input_per_m()
        + output_tokens / 1_000_000 * price_output_per_m()
    )


def record_llm_call(
    *, model: str, usage: dict, ttft_ms: float | None, total_ms: float
) -> None:
    """记一次模型调用。usage 来自 provider 回的 usage，不自己数 token。"""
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
    except Exception:  # noqa: BLE001 — 指标绝不能拖垮问答
        pass


def record_request(
    *, endpoint: str, first_token_ms: float | None, total_ms: float, ok: bool = True
) -> None:
    """记一次网页请求（/ask、/tutor）。first_token_ms 是"问题到第一个字"。"""
    try:
        with _lock:
            _requests.append(
                {
                    "endpoint": endpoint,
                    "first_token_ms": (
                        None if first_token_ms is None else round(float(first_token_ms), 1)
                    ),
                    "total_ms": round(float(total_ms), 1),
                    "ok": bool(ok),
                }
            )
    except Exception:  # noqa: BLE001
        pass


def _pct(values: list[float], p: float) -> float | None:
    """线性插值分位数（样本少时比"取第 k 个"更稳）。"""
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
    """单测用：清空。"""
    with _lock:
        _llm_calls.clear()
        _requests.clear()


def snapshot() -> dict:
    """当前进程的汇总：总量 + p50/p95 + 最近几条。"""
    with _lock:
        llm = list(_llm_calls)
        reqs = list(_requests)

    in_tokens = sum(x["input_tokens"] for x in llm)
    out_tokens = sum(x["output_tokens"] for x in llm)
    cost = sum(x["cost_usd"] for x in llm)
    ttft = [x["ttft_ms"] for x in llm if x["ttft_ms"] is not None]
    llm_total = [x["total_ms"] for x in llm]
    req_first = [
        x["first_token_ms"] for x in reqs if x["first_token_ms"] is not None
    ]
    req_total = [x["total_ms"] for x in reqs]
    endpoints = Counter(x["endpoint"] for x in reqs)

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
            "first_token_ms": {"p50": _pct(req_first, 50), "p95": _pct(req_first, 95)},
            "total_ms": {"p50": _pct(req_total, 50), "p95": _pct(req_total, 95)},
            "failed": sum(1 for x in reqs if not x["ok"]),
        },
        "pricing": {
            "currency": "USD",
            "input_per_m": price_input_per_m(),
            "output_per_m": price_output_per_m(),
            "note": "设 FINRAG_PRICE_INPUT_PER_M / FINRAG_PRICE_OUTPUT_PER_M 才有成本估算",
        },
        "recent_llm": llm[-5:],
        "recent_requests": reqs[-5:],
        "boundary": "进程内环形窗口（200 条），不落库；重启归零；不记录问题原文",
    }