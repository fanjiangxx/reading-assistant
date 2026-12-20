"""多轮会话。只有显式关闭持久化时使用本进程内存。"""

from __future__ import annotations

import json
import uuid
from threading import RLock
from typing import TypedDict

import pymysql

import cache as cache
from db import legacy_owner
from session_backend import (
    SessionError,
    TurnAnchor,
    access,
    cursor,
    load_json,
    lock_session,
    record,
    session_document,
    storage,
)

# prompt 窗口：每会话最多带最近若干条消息（user+assistant 成对，约 3 轮）。
_MAX_MESSAGES = 6

# 侧栏标题长度
_TITLE_LEN = 40
_OWNED = "s2-"


def _prefix(owner_id: int | None) -> str:
    return f"{_OWNED}{owner_id}-" if owner_id is not None else "s-"


def session_visible(sid: str, owner_id: int | None) -> bool:
    if sid.casefold().startswith(_OWNED):
        return owned_session(sid, owner_id)
    return _legacy_visible(owner_id)


def _legacy_visible(owner_id: int | None) -> bool:
    # Local maintenance and the original personal library retain unassigned history.
    return owner_id is None or owner_id == legacy_owner()


class Message(TypedDict, total=False):
    role: str  # "user" | "assistant"
    content: str
    hits: list[dict]  # 这一轮检索到的 Top K（绑在 assistant 消息上）
    meta: dict  # 引用校验等附加信息


_sessions: dict[str, list[Message]] = {}
_mem_meta: dict[str, str] = {}
_titles: dict[str, str] = {}
_retired_legacy: set[str] = set()
_catalog = RLock()


def owned_session(sid: str, owner_id: int | None) -> bool:
    return owner_id is not None and sid.startswith(_prefix(owner_id))


def _verify(sid, owner_id):
    if owner_id is not None and not session_visible(sid, owner_id):
        raise SessionError("missing")


def _select(cur, sid, limit):
    if limit:
        cur.execute(
            "SELECT role, content, hits, meta FROM sessions "
            "WHERE session_id = CAST(%s AS BINARY) ORDER BY id DESC LIMIT %s",
            (sid, limit),
        )
        rows = list(reversed(cur.fetchall()))
    else:
        cur.execute(
            "SELECT role, content, hits, meta FROM sessions "
            "WHERE session_id = CAST(%s AS BINARY) ORDER BY id",
            (sid,),
        )
        rows = cur.fetchall()
    return [
        {
            "role": r[0],
            "content": r[1],
            "hits": load_json(r[2]) or [],
            "meta": load_json(r[3]) or {},
        }
        for r in rows
    ]


def _fetch(sid: str, limit: int | None, *, doc_id="", require=False) -> list[Message]:
    with access(cursor, sid) as cur:
        if cur is None:
            if require:
                _verify_memory(sid, doc_id)
            rows = _sessions.get(sid, [])
            return list(rows[-limit:] if limit else rows)
        if require:
            lock_session(cur, sid, doc_id)
        return _select(cur, sid, limit)


def get(session_id: str) -> list[Message]:
    sid = (session_id or "").strip()
    return _fetch(sid, _MAX_MESSAGES) if sid else []


def messages(
    session_id: str, *, fresh: bool = False, doc_id="", require=False, owner_id=None
) -> list[Message]:
    """直接读取权威历史。旧调用的 fresh 参数保留，两种方式都不读未版本化缓存。"""
    sid = (session_id or "").strip()
    _verify(sid, owner_id)
    return _fetch(sid, None, doc_id=doc_id.strip(), require=require) if sid else []


def _verify_memory(sid, doc_id, parent=None):
    if sid not in _sessions or (
        doc_id and _mem_meta.get(sid) not in (None, "", doc_id)
    ):
        raise SessionError("missing")
    if parent is not None:
        rows = _sessions[sid]
        if rows is not parent.user or not 0 <= parent.offset < len(rows):
            raise SessionError("missing")
        question = rows[parent.offset]
        if question.get("role") != "user":
            raise SessionError("missing")
        parent.verify(question.get("meta"))


def _append_memory(
    sid: str,
    role: str,
    text: str,
    doc_id: str = "",
    hits: list[dict] | None = None,
    meta: dict | None = None,
):
    message: Message = {
        "role": role,
        "content": text,
        "hits": list(hits or []),
        "meta": dict(meta or {}),
    }
    with _catalog:
        if not _mem_meta.get(sid):
            _mem_meta[sid] = doc_id
        _sessions.setdefault(sid, []).append(message)


def _commit_memory(
    sid, role, text, doc_id, hits, meta, history, parent, explicit_scope
):
    if sid in _retired_legacy:
        raise SessionError("missing")
    if role != "user" or sid in _sessions or sid.casefold().startswith(_OWNED):
        _verify_memory(sid, "", parent)
    if history is not None:
        history.extend(_sessions.get(sid, [])[-_MAX_MESSAGES:])
    book = session_document(_mem_meta.get(sid), doc_id, history, explicit_scope)
    _append_memory(sid, role, text, book, hits, meta)
    if history is not None:
        rows = _sessions[sid]
        return TurnAnchor(book, rows, (meta or {}).get("question_id", ""), len(rows) - 1)
    return None


def append(
    session_id: str,
    role: str,
    content: str,
    doc_id: str = "",
    hits: list[dict] | None = None,
    meta: dict | None = None,
    *,
    owner_id=None,
    history=None,
    parent=None,
    explicit_scope=False,
    before_write=None,
):
    sid = (session_id or "").strip()
    text = (content or "").strip()
    if not sid or not text:
        raise SessionError("invalid")
    if role not in ("user", "assistant"):
        raise ValueError("role 须是 user 或 assistant")
    doc = (doc_id or "").strip()
    if role == "user" and history is not None and owned_session(sid, owner_id):
        meta = {**(meta or {}), "question_id": uuid.uuid4().hex}
    if parent is not None:
        doc = parent.doc_id
        if parent.question_id:
            meta = {**(meta or {}), "question_id": parent.question_id}
    title = text[:_TITLE_LEN] if role == "user" else ""
    local = storage() == "memory"
    if before_write is not None:
        before_write()
    try:
        with access(cursor, sid, write=True) as cur:
            _verify(sid, owner_id)
            if cur is None:
                return _commit_memory(
                    sid, role, text, doc, hits, meta, history, parent, explicit_scope
                )
            stored = ""
            if not local or sid.casefold().startswith(_OWNED) or parent is not None:
                stored = lock_session(cur, sid, "", parent=parent)
            if history is not None:
                history.extend(_select(cur, sid, _MAX_MESSAGES))
            doc = session_document(stored, doc, history, explicit_scope)
            key = record(cur, sid, role, text, doc, title, _encode(hits), _encode(meta))
            if history is not None and not key:
                raise SessionError("failed")
            if history is not None:
                return TurnAnchor(doc, key, (meta or {}).get("question_id", ""))
            return None
    except (pymysql.err.OperationalError, pymysql.err.InterfaceError):
        if not local:
            raise
        _verify(sid, owner_id)
        return _commit_memory(
            sid, role, text, doc, hits, meta, history, parent, explicit_scope
        )


def _encode(value):
    return (
        json.dumps(value, ensure_ascii=False, default=str)
        if value is not None
        else None
    )


def list_sessions(
    doc_id: str, limit: int = 100, *, owner_id: int | None = None
) -> list[dict]:
    want = (doc_id or "").strip()
    if not want:
        return []
    with access(cursor) as cur:
        if cur is None:
            out = []
            with _catalog:
                for sid, msgs in _sessions.items():
                    if _mem_meta.get(sid) != want or not session_visible(sid, owner_id):
                        continue
                    first = next(
                        (m["content"] for m in msgs if m["role"] == "user"), ""
                    )
                    title = _titles.get(sid) or first[:_TITLE_LEN]
                    out.append(
                        dict(
                            session_id=sid,
                            title=title,
                            updated_at="",
                            messages=len(msgs),
                        )
                    )
            return list(reversed(out))[:limit]
        cur.execute(
            """
            SELECT m.session_id, m.title, m.updated_at, COUNT(s.id)
            FROM session_meta m
            LEFT JOIN sessions s ON s.session_id = CAST(m.session_id AS BINARY)
            WHERE m.doc_id = CAST(%s AS BINARY)
              AND (m.session_id NOT LIKE %s OR CAST(m.session_id AS BINARY) LIKE %s)
            GROUP BY m.session_id, m.title, m.updated_at
            ORDER BY m.updated_at DESC
            LIMIT %s
            """,
            (want, _OWNED + "%" if _legacy_visible(owner_id) else "%", _prefix(owner_id) + "%", limit),
        )
        rows = cur.fetchall()
    return [
        {
            "session_id": r[0],
            "title": r[1] or "(未命名会话)",
            "updated_at": (r[2].isoformat() + "Z") if r[2] else "",
            "messages": int(r[3] or 0),
        }
        for r in rows
        if session_visible(r[0], owner_id)
    ]


def create_session(doc_id: str, *, owner_id: int | None = None) -> str:
    want = (doc_id or "").strip()
    if not want or len(want) > 255:
        raise SessionError("invalid")
    prefix = _prefix(owner_id)
    sid = prefix + uuid.uuid4().hex
    with access(cursor, write=True) as cur:
        if cur is None:
            with _catalog:
                for old, msgs in _sessions.items():
                    if (
                        old.startswith(prefix)
                        and _mem_meta.get(old) == want
                        and not msgs
                    ):
                        return old
                _sessions[sid] = []
                _mem_meta[sid] = want
                return sid
        cur.execute(
            """
            SELECT m.session_id FROM session_meta m
            WHERE m.doc_id = CAST(%s AS BINARY) AND CAST(m.session_id AS BINARY) LIKE %s
              AND NOT EXISTS (
                SELECT 1 FROM sessions s WHERE s.session_id = CAST(m.session_id AS BINARY)
              )
            ORDER BY m.updated_at DESC LIMIT 1 FOR UPDATE
            """,
            (want, prefix + "%"),
        )
        row = cur.fetchone()
        if row and row[0].startswith(prefix):
            return row[0]
        cur.execute(
            "INSERT INTO session_meta (session_id, doc_id, title) VALUES (%s, %s, '')",
            (sid, want),
        )
        return sid


def rename_session(session_id: str, title: str, *, owner_id=None, doc_id="") -> bool:
    sid = (session_id or "").strip()
    text = title.strip()[:_TITLE_LEN] if isinstance(title, str) else ""
    if not text or not sid:
        raise SessionError("invalid")
    with access(cursor, sid, write=True) as cur:
        _verify(sid, owner_id)
        if cur is None:
            _verify_memory(sid, doc_id)
            with _catalog:
                _titles[sid] = text
        else:
            lock_session(cur, sid, doc_id)
            cur.execute(
                "UPDATE session_meta SET title = %s, updated_at = CURRENT_TIMESTAMP "
                "WHERE session_id = CAST(%s AS BINARY)",
                (text, sid),
            )
    return True


def session_exists(session_id: str) -> bool:
    sid = (session_id or "").strip()
    if not sid:
        return False
    try:
        with access(cursor, sid) as cur:
            if cur is None:
                return sid in _sessions
            cur.execute(
                "SELECT 1 FROM session_meta WHERE session_id = CAST(%s AS BINARY) LIMIT 1",
                (sid,),
            )
            return cur.fetchone() is not None
    except (pymysql.err.OperationalError, pymysql.err.InterfaceError):
        if storage() == "memory":
            return False
        raise


def delete_session(session_id: str, *, owner_id=None, doc_id="") -> bool:
    sid = (session_id or "").strip()
    if not sid:
        raise SessionError("invalid")
    with access(cursor, sid, write=True) as cur:
        _verify(sid, owner_id)
        if cur is None:
            _verify_memory(sid, doc_id)
            with _catalog:
                if not sid.casefold().startswith(_OWNED):
                    _retired_legacy.add(sid)
                _sessions.pop(sid)
                _mem_meta.pop(sid, None)
                _titles.pop(sid, None)
        else:
            lock_session(cur, sid, doc_id)
            cur.execute(
                "DELETE FROM sessions WHERE session_id = CAST(%s AS BINARY)", (sid,)
            )
            cur.execute(
                "DELETE FROM session_meta WHERE session_id = CAST(%s AS BINARY)", (sid,)
            )
    return True


clear = delete_session


def last_user_question(history: list[Message] | list[dict]) -> str | None:
    """历史上最近一条 user 内容；没有则 None。"""
    for msg in reversed(history or []):
        if msg.get("role") == "user" and (msg.get("content") or "").strip():
            return str(msg["content"]).strip()
    return None
