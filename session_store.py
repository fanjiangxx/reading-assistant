"""多轮会话：MySQL 为主，进程内字典为降级。

对外四个函数签名不变（get / append / clear / last_user_question），
所以业务代码（main.py、tutor_agent.py）一行都不用改：
数据库可用时重启不丢上下文，不可用时退回内存，行为与加库之前一致。
"""

from __future__ import annotations

import logging
from typing import TypedDict

from db import cursor

logger = logging.getLogger(__name__)

# 每会话最多保留最近若干条消息（user+assistant 成对，约 3 轮）。
_MAX_MESSAGES = 6


class Message(TypedDict):
    role: str  # "user" | "assistant"
    content: str


# 降级用：数据库不可用时退回这里（重启即丢，与旧版行为一致）。
_sessions: dict[str, list[Message]] = {}


def _fetch(sid: str) -> list[Message] | None:
    """从库读最近若干条；库不可用返回 None（用于区分「空会话」与「没库」）。"""
    with cursor() as cur:
        if cur is None:
            return None
        try:
            cur.execute(
                "SELECT role, content FROM sessions WHERE session_id = %s "
                "ORDER BY seq DESC LIMIT %s",
                (sid, _MAX_MESSAGES),
            )
            rows = cur.fetchall()
        except Exception:  # noqa: BLE001
            logger.exception("读 sessions 失败，本轮退回内存")
            return None
    return [{"role": r[0], "content": r[1]} for r in reversed(rows)]


def get(session_id: str) -> list[Message]:
    """返回该会话消息副本；未知 id 得到空列表。"""
    sid = (session_id or "").strip()
    if not sid:
        return []
    rows = _fetch(sid)
    if rows is None:
        return list(_sessions.get(sid, []))
    return rows


def _append_memory(sid: str, role: str, text: str) -> None:
    bucket = _sessions.setdefault(sid, [])
    bucket.append({"role": role, "content": text})
    if len(bucket) > _MAX_MESSAGES:
        del bucket[: len(bucket) - _MAX_MESSAGES]


def append(session_id: str, role: str, content: str) -> None:
    """追加一条消息并截断到上限。"""
    sid = (session_id or "").strip()
    text = (content or "").strip()
    if not sid or not text:
        return
    if role not in ("user", "assistant"):
        raise ValueError(f"role 须是 user 或 assistant，收到: {role!r}")
    with cursor() as cur:
        if cur is None:
            _append_memory(sid, role, text)
            return
        try:
            cur.execute(
                "SELECT COALESCE(MAX(seq), 0) FROM sessions WHERE session_id = %s",
                (sid,),
            )
            seq = int((cur.fetchone() or [0])[0] or 0) + 1
            cur.execute(
                "INSERT INTO sessions (session_id, seq, role, content) VALUES (%s, %s, %s, %s)",
                (sid, seq, role, text),
            )
            # 超过上限的老消息在库里也裁掉，避免表无限长。
            cur.execute(
                "DELETE FROM sessions WHERE session_id = %s AND seq <= %s",
                (sid, seq - _MAX_MESSAGES),
            )
        except Exception:  # noqa: BLE001
            logger.exception("写 sessions 失败，本轮回退内存")
            _append_memory(sid, role, text)


def clear(session_id: str) -> None:
    """清空该会话（内存与库都清）。"""
    sid = (session_id or "").strip()
    if not sid:
        return
    _sessions.pop(sid, None)
    with cursor() as cur:
        if cur is None:
            return
        try:
            cur.execute("DELETE FROM sessions WHERE session_id = %s", (sid,))
        except Exception:  # noqa: BLE001
            logger.exception("清理 sessions 失败：%s", sid)


def last_user_question(history: list[Message] | list[dict]) -> str | None:
    """历史上最近一条 user 内容；没有则 None。"""
    for msg in reversed(history or []):
        if msg.get("role") == "user" and (msg.get("content") or "").strip():
            return str(msg["content"]).strip()
    return None