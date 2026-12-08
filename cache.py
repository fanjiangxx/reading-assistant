"""Redis 薄层：会话缓存 + 运行统计。

设计约束与 db.py 一致：**调用方不被绑死**。Redis 连不上时 `client()` 返回 None，
会话继续读 MySQL / 内存，限流放行；只是没有缓存加速。`FINRAG_REDIS=off` 可强制关。

只做两件事：
- JSON 读写（会话整段消息缓存，TTL 见 FINRAG_CACHE_TTL）
- 轻量计数器（缓存命中/失效，给 /version 看，不参与业务判断）
"""

from __future__ import annotations

import json
import logging
import os
import re
import time

logger = logging.getLogger(__name__)

# 连接失败后 30 秒内不再重试，避免每个请求都卡在 connect timeout 上。
_RETRY_SECONDS = 30

# P3：书库列表短缓存。写 documents / 上传 / 删除时统一删这个 key。
LIBRARY_KEY = "finrag:lib:v1"

_cached: bool | None = None
_reason = ""
_client = None
_retry_at = 0.0


def mode() -> str:
    """auto（默认）/ off。"""
    return (os.getenv("FINRAG_REDIS", "auto") or "auto").strip().lower()


def _url() -> str:
    """REDIS_URL 优先；否则本机 6380（compose 映射端口，避开本机 6379）。"""
    raw = (os.getenv("REDIS_URL") or "").strip()
    if raw:
        return raw
    host = (os.getenv("REDIS_HOST") or "127.0.0.1").strip() or "127.0.0.1"
    port = (os.getenv("REDIS_PORT") or "6380").strip() or "6380"
    return f"redis://{host}:{port}/0"


def url() -> str:
    """给 rate_limit 复用同一个地址。"""
    return _url()


def library_ttl() -> int:
    """书库列表缓存秒数；默认 15 秒，上传/删除会主动删 key，不靠 TTL 兜底。"""
    try:
        return max(1, int(os.getenv("FINRAG_LIBRARY_TTL", "15") or "15"))
    except ValueError:
        return 15


def safe_url() -> str:
    """日志/接口里不暴露密码。"""
    return re.sub(r"://[^/@]+@", "://***@", _url())


def client():
    """惰性建连接并 ping 一次；不可用返回 None（进程内缓存结果，失败 30 秒后重试）。"""
    global _cached, _reason, _client, _retry_at
    if _cached is True:
        return _client
    now = time.monotonic()
    if _cached is False and now < _retry_at:
        return None
    if mode() == "off":
        _cached, _client, _reason = False, None, "FINRAG_REDIS=off（强制降级）"
        return None
    try:
        import redis  # 延迟导入：没装也能跑降级路径

        conn = redis.Redis.from_url(
            _url(),
            decode_responses=True,
            socket_connect_timeout=1,
            socket_timeout=1,
            health_check_interval=30,
        )
        conn.ping()
    except Exception as exc:  # noqa: BLE001
        _cached, _client = False, None
        _reason = f"{type(exc).__name__}: {exc}"[:200]
        _retry_at = now + _RETRY_SECONDS
        logger.warning("Redis 不可用，缓存/限流降级：%s", _reason)
        return None

    _cached, _client, _reason = True, conn, ""
    logger.info("Redis 已连接：%s", safe_url())
    return _client


def get_json(key: str):
    """读 JSON；未命中/不可用返回 None。"""
    conn = client()
    if conn is None:
        return None
    try:
        raw = conn.get(key)
    except Exception:  # noqa: BLE001
        logger.exception("Redis GET 失败：%s", key)
        return None
    if raw is None:
        return None
    try:
        return json.loads(raw)
    except Exception:  # noqa: BLE001
        logger.warning("缓存内容不是合法 JSON，忽略：%s", key)
        return None


def set_json(key: str, value, ttl: int | None = None) -> bool:
    """写 JSON；ttl 秒。不可用返回 False，不抛异常。"""
    conn = client()
    if conn is None:
        return False
    try:
        payload = json.dumps(value, ensure_ascii=False, default=str)
        if ttl and ttl > 0:
            conn.set(key, payload, ex=ttl)
        else:
            conn.set(key, payload)
        return True
    except Exception:  # noqa: BLE001
        logger.exception("Redis SET 失败：%s", key)
        return False


def delete(*keys: str) -> None:
    conn = client()
    if conn is None or not keys:
        return
    try:
        conn.delete(*keys)
    except Exception:  # noqa: BLE001
        logger.exception("Redis DEL 失败：%s", keys)


def bump(name: str, amount: int = 1) -> None:
    """轻量统计计数器；失败静默（不能因为统计拖垮问答）。"""
    conn = client()
    if conn is None:
        return
    try:
        conn.incrby(f"finrag:stat:{name}", amount)
    except Exception:  # noqa: BLE001
        logger.debug("Redis 统计失败：%s", name, exc_info=True)


def stats(names: tuple[str, ...]) -> dict:
    conn = client()
    if conn is None:
        return {}
    try:
        values = conn.mget([f"finrag:stat:{n}" for n in names])
        return {n: int(v or 0) for n, v in zip(names, values)}
    except Exception:  # noqa: BLE001
        logger.exception("Redis 统计读取失败")
        return {}


def status() -> dict:
    """给 /version 用：缓存到底有没有真的接上（会 ping 一次，不只信缓存的旧结论）。"""
    global _cached, _client, _reason, _retry_at
    conn = client()
    if conn is not None:
        try:
            conn.ping()
        except Exception as exc:  # noqa: BLE001
            _cached, _client = False, None
            _reason = f"{type(exc).__name__}: {exc}"[:200]
            _retry_at = time.monotonic() + _RETRY_SECONDS
            logger.warning("Redis 连接已失效：%s", _reason)
            conn = None
    ok = conn is not None
    out = {
        "backend": "redis" if ok else "fallback",
        "mode": mode(),
        "url": safe_url(),
        "reason": _reason,
    }
    if ok:
        try:
            out["keys"] = int(conn.dbsize())
            out["server"] = str(conn.info("server").get("redis_version") or "")
            out["stats"] = stats(
                (
                    "sess_hit",
                    "sess_miss",
                    "sess_set",
                    "sess_del",
                    "lib_hit",
                    "lib_miss",
                    "lib_set",
                )
            )
        except Exception:  # noqa: BLE001
            logger.debug("Redis status 读取失败", exc_info=True)
    return out