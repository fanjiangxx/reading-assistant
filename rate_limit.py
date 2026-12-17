"""按身份使用滑动窗口。显式关闭 Redis 时只在本进程计数。"""

from __future__ import annotations

import logging
import math
import os
import threading
import time

import cache

logger = logging.getLogger(__name__)

_RETRY_SECONDS = 30
_lock = threading.RLock()
_limiter = None
_local_state = "unprobed"
_probing = False
_shared = None
_confirmed = None
_retry_at = 0.0
_stats_retry_at = 0.0


def _config() -> tuple[int, int]:
    """每分钟 N 次，窗口秒数。环境变量改完重启生效。"""
    try:
        per = max(1, int(os.getenv("FINRAG_RATE_PER_MIN", "12")))
    except ValueError:
        per = 12
    try:
        window = max(1, int(os.getenv("FINRAG_RATE_WINDOW", "60")))
    except ValueError:
        window = 60
    return per, window


def _get_limiter():
    global _limiter, _shared
    from limits import storage, strategies

    if cache.mode() == "off":
        if _limiter is None:
            _limiter = strategies.MovingWindowRateLimiter(storage.MemoryStorage())
        return _limiter
    if _shared is None and time.monotonic() >= _retry_at:
        store = storage.RedisStorage(cache.url(), **cache.redis_options())
        _shared = strategies.MovingWindowRateLimiter(store)
    return _shared


def _backoff(limiter):
    global _shared, _retry_at, _confirmed, _stats_retry_at
    with _lock:
        if limiter is _shared:
            _confirmed = _shared = None
            _stats_retry_at = 0.0
            _retry_at = time.monotonic() + _RETRY_SECONDS
            logger.warning("共享限流暂不可用，本轮降级")


def _delay(limiter, rate, who, window):
    global _stats_retry_at
    if limiter is _shared and time.monotonic() < _stats_retry_at:
        return window
    try:
        stats = limiter.get_window_stats(rate, "finrag", who)
        seconds = max(1, math.ceil(float(stats.reset_time) - time.time()))
    except Exception:
        # hit 已拒绝。窗口详情失败不能改变准入结果。
        with _lock:
            if limiter is _shared:
                _stats_retry_at = time.monotonic() + _RETRY_SECONDS
        return window
    with _lock:
        if limiter is _shared:
            _stats_retry_at = 0.0
    return seconds


def _admit(limiter, rate, who, info):
    global _confirmed
    if limiter is None:
        return True, dict(info, degraded=True)
    try:
        accepted = limiter.hit(rate, "finrag", who)
    except Exception:
        if limiter is _limiter:
            raise
        _backoff(limiter)
        return True, dict(info, degraded=True)
    if limiter is _shared and _confirmed is not limiter:
        with _lock:
            if limiter is _shared:
                _confirmed = limiter
    if accepted:
        return True, info
    return False, dict(info, retry_after=_delay(limiter, rate, who, info["window"]))


def check(identity: str) -> tuple[bool, dict]:
    global _local_state, _probing
    from limits import RateLimitItemPerSecond

    per, window = _config()
    info = {"limit": per, "window": window}
    who = (identity or "anonymous").strip() or "anonymous"
    rate = RateLimitItemPerSecond(per, window)
    if cache.mode() == "off":
        try:
            with _lock:
                local = _get_limiter()
            result = _admit(local, rate, who, info)
        except Exception:
            _local_state = "failed"
            raise
        _local_state = "ready"
        return result
    active = _confirmed
    if active is not None:
        return _admit(active, rate, who, info)
    # RedisStorage 惰性连接，首个 hit 才能证实可用。
    with _lock:
        if _probing:
            return True, dict(info, degraded=True)
        _probing = True
        try:
            try:
                shared = _get_limiter()
            except Exception:
                _backoff(None)
                shared = None
            return _admit(shared, rate, who, info)
        finally:
            _probing = False


def status() -> dict:
    per, window = _config()
    mode = cache.mode()
    local = mode == "off"
    if local:
        state, backend = _local_state, "memory"
    elif _confirmed is not None:
        state = "degraded" if _stats_retry_at else "ready"
        backend = "redis"
    elif _retry_at:
        state, backend = "unavailable", "fallback"
    else:
        state, backend = "unprobed", "unknown"
    return {
        "enabled": state in {"ready", "degraded"},
        "limit": per,
        "window": window,
        "mode": mode,
        "backend": backend,
        "state": state,
        "reason": "unavailable"
        if state in {"unavailable", "degraded"}
        else "failed"
        if state == "failed"
        else "",
    }
