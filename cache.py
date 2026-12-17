"""可选 Redis 缓存。只有实际读写建立连接，状态读取不执行服务命令。"""

from __future__ import annotations

import json
import logging
import os
import threading
import time

logger = logging.getLogger(__name__)

# 连接失败后 30 秒内不再重试，避免每个请求都卡在 connect timeout 上。
_RETRY_SECONDS = 30

# P3：书库列表短缓存。写 documents / 上传 / 删除时统一删这个 key。
LIBRARY_KEY = "finrag:lib:v1"

_lock = threading.RLock()
_client = None
_connecting = False
_retry_at = 0.0


def mode() -> str:
    """auto（默认）/ off。"""
    return (os.getenv("FINRAG_REDIS", "auto") or "auto").strip().lower()


def url() -> str:
    """REDIS_URL 优先；否则本机 6380（compose 映射端口，避开本机 6379）。"""
    raw = (os.getenv("REDIS_URL") or "").strip()
    if raw:
        return raw
    host = (os.getenv("REDIS_HOST") or "127.0.0.1").strip() or "127.0.0.1"
    port = (os.getenv("REDIS_PORT") or "6380").strip() or "6380"
    return f"redis://{host}:{port}/0"


def library_ttl() -> int:
    """书库列表缓存秒数；默认 15 秒，上传/删除会主动删 key，不靠 TTL 兜底。"""
    try:
        return max(1, int(os.getenv("FINRAG_LIBRARY_TTL", "15") or "15"))
    except ValueError:
        return 15


def redis_options():
    from redis.backoff import NoBackoff
    from redis.retry import Retry

    return {"retry": Retry(NoBackoff(), 0), "socket_connect_timeout": 1, "socket_timeout": 1}


def _offline(conn):
    global _client, _retry_at
    with _lock:
        if _client is conn:
            _client = None
            _retry_at = time.monotonic() + _RETRY_SECONDS
            logger.warning("缓存暂不可用")


def client():
    global _client, _retry_at, _connecting
    if mode() == "off":
        return None
    with _lock:
        if _client is not None or _connecting or time.monotonic() < _retry_at:
            return _client
        _connecting = True
        try:
            import redis

            conn = redis.Redis.from_url(
                url(), decode_responses=True, health_check_interval=30, **redis_options()
            )
            if not conn.ping():
                _offline(None)
                return None
        except Exception:
            _offline(None)
            return None
        finally:
            _connecting = False
        _client = conn
        _retry_at = 0.0
        return conn


def get_json(key: str):
    conn = client()
    if conn is None:
        return None
    try:
        raw = conn.get(key)
    except Exception:
        _offline(conn)
        return None
    if raw is None:
        return None
    try:
        return json.loads(raw)
    except (TypeError, ValueError, RecursionError):
        logger.warning("缓存内容无法读取")
        return None


def set_json(key: str, value, ttl: int | None = None) -> bool:
    conn = client()
    if conn is None:
        return False
    try:
        payload = json.dumps(value, ensure_ascii=False, default=str)
    except (TypeError, ValueError, RecursionError):
        return False
    try:
        if ttl and ttl > 0:
            conn.set(key, payload, ex=ttl)
        else:
            conn.set(key, payload)
        return True
    except Exception:
        _offline(conn)
        return False


def delete(*keys: str) -> None:
    if not keys:
        return
    conn = client()
    if conn is not None:
        try:
            conn.delete(*keys)
        except Exception:
            _offline(conn)


def bump(name: str, amount: int = 1) -> None:
    conn = client()
    if conn is not None:
        try:
            conn.incrby(f"finrag:stat:{name}", amount)
        except Exception:
            _offline(conn)


def stats(names: tuple[str, ...]) -> dict:
    conn = client()
    if conn is None:
        return {}
    try:
        values = conn.mget([f"finrag:stat:{n}" for n in names])
    except Exception:
        _offline(conn)
        return {}
    try:
        return {n: int(v or 0) for n, v in zip(names, values, strict=False)}
    except (TypeError, ValueError):
        return {}


def status() -> dict:
    selected = mode()
    if selected == "off":
        state = "disabled"
    elif _client is not None:
        state = "ready"
    else:
        state = "unavailable" if _retry_at else "unprobed"
    return {
        "backend": "redis" if state == "ready" else "fallback",
        "mode": selected,
        "state": state,
        "url": "",
        "reason": "unavailable" if state == "unavailable" else "",
    }
