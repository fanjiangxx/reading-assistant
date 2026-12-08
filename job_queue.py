"""P1：上传任务队列 + 任务状态（Redis）。

为什么用 Redis 列表而不是进程内线程：
- API 只负责“收文件 + 入队”，重活交给独立 worker 容器；
- worker 可以重启，任务状态仍在 Redis（AOF），页面还能查到；
- `BLMOVE` 先把任务放进 processing 列表，成功再 ack；worker 崩溃后启动时 recover，避免任务凭空消失。

边界：单 worker；任务状态 TTL 24h；不做优先级/重试次数/取消。
"""

from __future__ import annotations

import json
import logging
import os
import time
import uuid

import cache

logger = logging.getLogger(__name__)

QUEUE_KEY = "finrag:upload:queue"
PROCESSING_KEY = "finrag:upload:processing"
JOB_PREFIX = "finrag:upload:job:"
_JOB_TTL = max(300, int(os.getenv("FINRAG_JOB_TTL", "86400") or "86400"))
_blocking_conn = None


def _blocking_client():
    """专门的阻塞连接：socket_timeout 必须大于 BLMOVE 的 timeout。

    普通 cache.client() 是 1 秒超时（给问答/健康检查用），拿它做 BLMOVE(timeout=5)
    会每 5 秒抛一次 TimeoutError，worker 看起来“活着”但取不到任务。
    """
    global _blocking_conn
    if _blocking_conn is not None:
        return _blocking_conn
    try:
        import redis

        _blocking_conn = redis.Redis.from_url(
            cache.url(),
            decode_responses=True,
            socket_connect_timeout=1,
            socket_timeout=10,
            health_check_interval=30,
        )
        return _blocking_conn
    except Exception:  # noqa: BLE001
        logger.exception("创建阻塞 Redis 连接失败")
        return None


def new_job_id() -> str:
    return "job-" + uuid.uuid4().hex[:12]


def _job_key(job_id: str) -> str:
    return JOB_PREFIX + (job_id or "").strip()


def set_job(job_id: str, **fields) -> bool:
    conn = cache.client()
    if conn is None:
        return False
    key = _job_key(job_id)
    mapping = {k: str(v) for k, v in fields.items() if v is not None}
    if not mapping:
        return False
    try:
        conn.hset(key, mapping=mapping)
        conn.expire(key, _JOB_TTL)
        return True
    except Exception:  # noqa: BLE001
        logger.exception("写任务状态失败：%s", job_id)
        return False


def get_job(job_id: str) -> dict | None:
    conn = cache.client()
    if conn is None:
        return None
    try:
        raw = conn.hgetall(_job_key(job_id))
    except Exception:  # noqa: BLE001
        logger.exception("读任务状态失败：%s", job_id)
        return None
    return raw or None


def enqueue(job_id: str, path: str, doc_id: str) -> bool:
    """写 queued 状态后入队；失败返回 False（调用方走同步降级）。"""
    conn = cache.client()
    if conn is None:
        return False
    payload = json.dumps(
        {"job_id": job_id, "path": str(path), "doc_id": doc_id},
        ensure_ascii=False,
    )
    try:
        if not set_job(
            job_id,
            status="queued",
            filename=doc_id,
            doc_id=doc_id,
            created_at=int(time.time()),
            updated_at=int(time.time()),
        ):
            return False
        conn.lpush(QUEUE_KEY, payload)
        return True
    except Exception:  # noqa: BLE001
        logger.exception("上传任务入队失败：%s", job_id)
        return False


def dequeue(timeout: int = 5) -> dict | None:
    """阻塞取任务；用 BLMOVE 放进 processing，成功再 ack。"""
    global _blocking_conn
    conn = _blocking_client()
    if conn is None:
        return None
    try:
        raw = conn.blmove(QUEUE_KEY, PROCESSING_KEY, timeout, src="RIGHT", dest="LEFT")
    except Exception:  # noqa: BLE001
        _blocking_conn = None
        logger.exception("取上传任务失败")
        return None
    if not raw:
        return None
    try:
        data = json.loads(raw)
    except Exception:  # noqa: BLE001
        logger.exception("任务内容不是合法 JSON")
        ack(raw)
        return None
    data["_raw"] = raw
    return data


def ack(raw: str) -> None:
    conn = cache.client()
    if conn is None or not raw:
        return
    try:
        conn.lrem(PROCESSING_KEY, 1, raw)
    except Exception:  # noqa: BLE001
        logger.exception("确认上传任务失败")


def recover() -> int:
    """worker 启动时把 processing 里未 ack 的任务搬回 queue。"""
    conn = cache.client()
    if conn is None:
        return 0
    moved = 0
    try:
        while conn.lmove(PROCESSING_KEY, QUEUE_KEY, src="RIGHT", dest="LEFT"):
            moved += 1
    except Exception:  # noqa: BLE001
        logger.exception("恢复上传任务失败")
    if moved:
        logger.warning("已把 %s 个未确认上传任务放回队列", moved)
    return moved