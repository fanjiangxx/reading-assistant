"""进程内多轮会话。重启丢失；不做登录/数据库。"""

from __future__ import annotations

from typing import TypedDict

# 每会话最多保留最近若干条消息（user+assistant 成对，约 3 轮）。
_MAX_MESSAGES = 6


class Message(TypedDict):
    role: str  # "user" | "assistant"
    content: str


_sessions: dict[str, list[Message]] = {}


def get(session_id: str) -> list[Message]:
    """返回该会话消息副本；未知 id 得到空列表。"""
    sid = (session_id or "").strip()
    if not sid:
        return []
    return list(_sessions.get(sid, []))


def append(session_id: str, role: str, content: str) -> None:
    """追加一条消息并截断到上限。"""
    sid = (session_id or "").strip()
    text = (content or "").strip()
    if not sid or not text:
        return
    if role not in ("user", "assistant"):
        raise ValueError(f"role 须是 user 或 assistant，收到: {role!r}")
    bucket = _sessions.setdefault(sid, [])
    bucket.append({"role": role, "content": text})
    if len(bucket) > _MAX_MESSAGES:
        del bucket[: len(bucket) - _MAX_MESSAGES]


def clear(session_id: str) -> None:
    """清空该会话。"""
    sid = (session_id or "").strip()
    if sid and sid in _sessions:
        del _sessions[sid]


def last_user_question(history: list[Message] | list[dict]) -> str | None:
    """历史上最近一条 user 内容；没有则 None。"""
    for msg in reversed(history or []):
        if msg.get("role") == "user" and (msg.get("content") or "").strip():
            return str(msg["content"]).strip()
    return None
