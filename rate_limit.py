"""接口限流：Redis 滑动窗口（limits 官方库的 MovingWindow）。

为什么用它：限流是横切能力，自己用 INCR 手搓容易在并发/窗口边界出错；
`limits` 是 Flask-Limiter / slowapi 的底层库，RedisStorage 支持滑动窗口。
连不上 Redis 时**放行**（fail-open）：本地没装 Redis 不能把问答堵死，只记日志。

身份：N3 阶段还没有登录（N4 才做 JWT），先按客户端 IP；N4 后把
`identity` 换成 `user:{id}` 即可，调用方只传一个字符串。
"""

from __future__ import annotations

import logging
import math
import os
import threading
import time

import cache

logger = logging.getLogger(__name__)

_RETRY_SECONDS = 30

_lock = threading.Lock()
_limiter = None
_failed_until = 0.0
_reason = ""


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
    """惰性建 limiter；失败返回 None（30 秒后再试）。"""
    global _limiter, _failed_until, _reason
    now = time.monotonic()
    if _limiter is not None:
        return _limiter
    if now < _failed_until:
        return None
    with _lock:
        if _limiter is not None:
            return _limiter
        if time.monotonic() < _failed_until:
            return None
        try:
            from limits import strategies, storage

            store = storage.RedisStorage(cache.url())
            _limiter = strategies.MovingWindowRateLimiter(store)
            _reason = ""
            logger.info("限流已接 Redis：%s", cache.safe_url())
        except Exception as exc:  # noqa: BLE001
            _reason = f"{type(exc).__name__}: {exc}"[:200]
            _failed_until = time.monotonic() + _RETRY_SECONDS
            logger.warning("限流不可用，暂时放行：%s", _reason)
            return None
    return _limiter


def check(identity: str) -> tuple[bool, dict]:
    """返回 (是否放行, 说明)。说明里带 limit/window/retry_after 给前端提示。"""
    global _limiter, _failed_until, _reason
    per, window = _config()
    who = (identity or "anonymous").strip() or "anonymous"
    limiter = _get_limiter()
    if limiter is None:
        return True, {"limit": per, "window": window, "degraded": True}

    from limits import RateLimitItemPerSecond

    rate = RateLimitItemPerSecond(per, window)
    try:
        if limiter.hit(rate, "finrag", who):
            return True, {"limit": per, "window": window}
        stats = limiter.get_window_stats(rate, "finrag", who)
        retry = max(1, math.ceil(float(stats.reset_time) - time.time()))
        return False, {"limit": per, "window": window, "retry_after": retry}
    except Exception as exc:  # noqa: BLE001
        _limiter = None  # 下次 check 走 _failed_until 的快速放行，不反复等超时
        _reason = f"{type(exc).__name__}: {exc}"[:200]
        _failed_until = time.monotonic() + _RETRY_SECONDS
        logger.warning("限流检查失败，本轮放行：%s", _reason)
        return True, {"limit": per, "window": window, "degraded": True}


def status() -> dict:
    """给 /version 用；不主动连 Redis，避免健康检查拖慢。"""
    per, window = _config()
    return {
        "enabled": True,
        "limit": per,
        "window": window,
        # 有缓存连接就说明 Redis 在；_limiter 可能还没被第一次请求初始化。
        "backend": "redis" if cache.client() is not None else "fallback",
        "reason": _reason,
    }