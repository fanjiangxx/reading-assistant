"""多轮会话：MySQL 为主，进程内字典为降级。

对外函数：
- get / append / clear / last_user_question：给问答链路用（get 只取最近 N 条，作为 prompt 窗口）
- list_sessions / messages / rename_session / delete_session：给侧栏会话列表用

设计要点：库里**保留全部消息**（可回看历史），而 get() 只返回最近 _MAX_MESSAGES 条，
避免上下文越滚越长、费用失真。
"""

from __future__ import annotations

import json
import logging
import os
import uuid
from typing import TypedDict

import pymysql

import cache
from db import cursor

logger = logging.getLogger(__name__)

# 会话缓存 TTL（秒）：消息写完就失效，这里只兜底"读多写少"的重复打开。
try:
    _CACHE_TTL = max(30, int(os.getenv("FINRAG_CACHE_TTL", "300") or "300"))
except ValueError:
    _CACHE_TTL = 300

# prompt 窗口：每会话最多带最近若干条消息（user+assistant 成对，约 3 轮）。
_MAX_MESSAGES = 6

# 侧栏标题长度
_TITLE_LEN = 40


class Message(TypedDict, total=False):
    role: str  # "user" | "assistant"
    content: str
    hits: list[dict]  # 这一轮检索到的 Top K（绑在 assistant 消息上）
    meta: dict  # 引用校验等附加信息


# 降级用：数据库不可用时退回这里（重启即丢，与旧版行为一致）。
_sessions: dict[str, list[Message]] = {}
# 降级时记住会话属于哪本书，侧栏才能按书过滤（空会话也要能列出来）。
_mem_meta: dict[str, str] = {}


def _cache_key(sid: str) -> str:
    # 带版本号：以后消息结构变了，换 v2 即可整批失效，不用扫 Redis。
    return f"finrag:sess:v1:{sid}"


def _drop_cache(sid: str) -> None:
    """消息有写就删缓存；下次读会从 MySQL 重新加载。"""
    cache.delete(_cache_key(sid))
    cache.bump("sess_del")


def _load_json(raw):
    """MySQL JSON 列可能返回 str，也可能已被驱动解成对象。"""
    if raw is None:
        return None
    if isinstance(raw, (list, dict)):
        return raw
    try:
        return json.loads(raw)
    except Exception:  # noqa: BLE001
        return None


def _fetch(sid: str, limit: int | None) -> list[Message] | None:
    """从库读消息；limit=None 读全部。库不可用返回 None。"""
    with cursor() as cur:
        if cur is None:
            return None
        try:
            if limit:
                cur.execute(
                    "SELECT role, content, hits, meta FROM sessions "
                    "WHERE session_id = %s ORDER BY id DESC LIMIT %s",
                    (sid, limit),
                )
                rows = list(reversed(cur.fetchall()))
            else:
                cur.execute(
                    "SELECT role, content, hits, meta FROM sessions "
                    "WHERE session_id = %s ORDER BY id",
                    (sid,),
                )
                rows = cur.fetchall()
        except Exception:  # noqa: BLE001
            logger.exception("读 sessions 失败")
            return None
    return [
        {
            "role": r[0],
            "content": r[1],
            "hits": _load_json(r[2]) or [],
            "meta": _load_json(r[3]) or {},
        }
        for r in rows
    ]


def get(session_id: str) -> list[Message]:
    """问答用的窗口：最近 N 条。"""
    sid = (session_id or "").strip()
    if not sid:
        return []
    cached = cache.get_json(_cache_key(sid))
    if isinstance(cached, list):
        cache.bump("sess_hit")
        return cached[-_MAX_MESSAGES:]
    cache.bump("sess_miss")
    rows = _fetch(sid, _MAX_MESSAGES)
    if rows is None:
        return list(_sessions.get(sid, []))[-_MAX_MESSAGES:]
    return rows


def messages(session_id: str) -> list[Message]:
    """侧栏回看用的完整历史（不截断）。"""
    sid = (session_id or "").strip()
    if not sid:
        return []
    key = _cache_key(sid)
    cached = cache.get_json(key)
    if isinstance(cached, list):
        cache.bump("sess_hit")
        return cached
    cache.bump("sess_miss")
    rows = _fetch(sid, None)
    if rows is None:
        return list(_sessions.get(sid, []))
    # 空会话也缓存：新建的空会话反复点开时不必每次都打 MySQL。
    if cache.set_json(key, rows, _CACHE_TTL):
        cache.bump("sess_set")
    return rows


def _append_memory(
    sid: str,
    role: str,
    text: str,
    doc_id: str = "",
    hits: list[dict] | None = None,
    meta: dict | None = None,
) -> None:
    bucket = _sessions.setdefault(sid, [])
    bucket.append(
        {
            "role": role,
            "content": text,
            "hits": list(hits or []),
            "meta": dict(meta or {}),
        }
    )
    if doc_id:
        _mem_meta.setdefault(sid, doc_id)


def _touch_meta(cur, sid: str, doc_id: str, title: str) -> None:
    """维护会话元数据：标题只取第一条用户消息，doc_id 只在为空时补。"""
    cur.execute(
        """
        INSERT INTO session_meta (session_id, doc_id, title)
        VALUES (%s, %s, %s)
        ON DUPLICATE KEY UPDATE
          doc_id     = IF(doc_id = '', VALUES(doc_id), doc_id),
          title      = IF(title  = '', VALUES(title),  title),
          updated_at = CURRENT_TIMESTAMP
        """,
        (sid, doc_id or "", title or ""),
    )


def append(
    session_id: str,
    role: str,
    content: str,
    doc_id: str = "",
    hits: list[dict] | None = None,
    meta: dict | None = None,
) -> None:
    """追加一条消息。hits/meta 一般只挂在 assistant 消息上。"""
    sid = (session_id or "").strip()
    text = (content or "").strip()
    if not sid or not text:
        return
    if role not in ("user", "assistant"):
        raise ValueError(f"role 须是 user 或 assistant，收到: {role!r}")
    title = text[:_TITLE_LEN] if role == "user" else ""
    hits_json = (
        json.dumps(hits, ensure_ascii=False, default=str)
        if hits is not None
        else None
    )
    meta_json = (
        json.dumps(meta, ensure_ascii=False, default=str)
        if meta is not None
        else None
    )
    with cursor() as cur:
        if cur is None:
            _append_memory(sid, role, text, doc_id, hits, meta)
            _drop_cache(sid)
            return
        try:
            # 单条 INSERT，用自增 id 排序；不再 SELECT MAX(seq)+1。
            # 之前同一会话两个并发写会撞 UNIQUE(session_id, seq)，异常被吞后
            # 只写进内存列表，而 get() 读的是数据库 → 消息静默消失。
            cur.execute(
                "INSERT INTO sessions "
                "(session_id, role, content, hits, meta) "
                "VALUES (%s, %s, %s, %s, %s)",
                (sid, role, text, hits_json, meta_json),
            )
        except (pymysql.err.OperationalError, pymysql.err.InterfaceError) as exc:
            # 数据库真断了才退回内存（此时 get() 读库失败，也会读内存）。
            logger.warning("写 sessions 时数据库不可用，本轮退回内存：%s", exc)
            _append_memory(sid, role, text, doc_id, hits, meta)
        except Exception:
            # 其它错误直接抛给调用方：宁可报错，也不要把消息写进没人读的地方。
            logger.exception("写 sessions 失败（未降级）")
            raise
        else:
            # 消息已落库；元数据（标题/所属书）失败不该把整轮判失败。
            try:
                _touch_meta(cur, sid, doc_id, title)
            except Exception:  # noqa: BLE001
                logger.exception("更新 session_meta 失败：%s", sid)
    _drop_cache(sid)


def clear(session_id: str) -> None:
    """清空该会话（内存与库都清）。"""
    sid = (session_id or "").strip()
    if not sid:
        return
    _sessions.pop(sid, None)
    _mem_meta.pop(sid, None)
    with cursor() as cur:
        if cur is None:
            _drop_cache(sid)
            return
        try:
            cur.execute("DELETE FROM sessions WHERE session_id = %s", (sid,))
            cur.execute("DELETE FROM session_meta WHERE session_id = %s", (sid,))
        except Exception:  # noqa: BLE001
            logger.exception("清理 sessions 失败：%s", sid)
    _drop_cache(sid)


def list_sessions(doc_id: str, limit: int = 100) -> list[dict]:
    """某本书下的会话列表，按最近活跃排序。"""
    want = (doc_id or "").strip()
    if not want:
        return []
    with cursor() as cur:
        if cur is None:
            out = []
            for sid, msgs in _sessions.items():
                if _mem_meta.get(sid, "") != want:
                    continue
                first = next((m["content"] for m in msgs if m["role"] == "user"), "")
                out.append(
                    {
                        "session_id": sid,
                        "title": first[:_TITLE_LEN],
                        "updated_at": "",
                        "messages": len(msgs),
                    }
                )
            return list(reversed(out))[:limit]
        try:
            cur.execute(
                """
                SELECT m.session_id, m.title, m.updated_at, COUNT(s.id)
                FROM session_meta m
                LEFT JOIN sessions s ON s.session_id = m.session_id
                WHERE m.doc_id = %s
                GROUP BY m.session_id, m.title, m.updated_at
                ORDER BY m.updated_at DESC
                LIMIT %s
                """,
                (want, limit),
            )
            rows = cur.fetchall()
        except Exception:  # noqa: BLE001
            logger.exception("列出自会话失败：%s", want)
            return []
    return [
        {
            "session_id": r[0],
            "title": r[1] or "(未命名会话)",
            # MySQL 的 DATETIME 是 UTC（容器默认）；带 Z 交给浏览器换成本地时间。
            "updated_at": (r[2].isoformat() + "Z") if r[2] else "",
            "messages": int(r[3] or 0),
        }
        for r in rows
    ]


def create_session(doc_id: str) -> str:
    """在某本书下建一个空会话；已有空会话就复用，避免点两次 + 堆一串空壳。"""
    want = (doc_id or "").strip()
    if not want:
        return ""
    sid = "s-" + uuid.uuid4().hex[:12]
    with cursor() as cur:
        if cur is None:
            # 无库降级：内存里占一个槽并记住归属，列表立即可见（重启即丢）。
            for old_sid, msgs in _sessions.items():
                if _mem_meta.get(old_sid) == want and not msgs:
                    return old_sid
            _sessions.setdefault(sid, [])
            _mem_meta[sid] = want
            return sid
        try:
            cur.execute(
                """
                SELECT m.session_id
                FROM session_meta m
                LEFT JOIN sessions s ON s.session_id = m.session_id
                WHERE m.doc_id = %s
                GROUP BY m.session_id
                HAVING COUNT(s.id) = 0
                ORDER BY MAX(m.updated_at) DESC
                LIMIT 1
                """,
                (want,),
            )
            row = cur.fetchone()
            if row:
                return row[0]
            cur.execute(
                "INSERT INTO session_meta (session_id, doc_id, title) "
                "VALUES (%s, %s, '')",
                (sid, want),
            )
            return sid
        except Exception:  # noqa: BLE001
            logger.exception("建会话失败：%s", want)
            return ""


def rename_session(session_id: str, title: str) -> bool:
    sid = (session_id or "").strip()
    text = (title or "").strip()[:_TITLE_LEN]
    if not sid or not text:
        return False
    with cursor() as cur:
        if cur is None:
            return False
        try:
            cur.execute(
                "UPDATE session_meta SET title = %s, updated_at = CURRENT_TIMESTAMP "
                "WHERE session_id = %s",
                (text, sid),
            )
            return True
        except Exception:  # noqa: BLE001
            logger.exception("重命名会话失败：%s", sid)
            return False


def session_exists(session_id: str) -> bool:
    """会话是否还在。给流的中断收尾用：用户已删就别再把它写回来。"""
    sid = (session_id or "").strip()
    if not sid:
        return False
    if sid in _sessions or sid in _mem_meta:
        return True
    with cursor() as cur:
        if cur is None:
            return False
        try:
            cur.execute(
                "SELECT 1 FROM session_meta WHERE session_id = %s LIMIT 1", (sid,)
            )
            return cur.fetchone() is not None
        except Exception:  # noqa: BLE001
            # 查不到就当作“不存在”：宁可少写一条收尾消息，
            # 也不要把用户刚删掉的会话重新写回来。
            logger.exception("查询会话是否存在失败：%s", sid)
            return False


def delete_session(session_id: str) -> bool:
    sid = (session_id or "").strip()
    if not sid:
        return False
    _sessions.pop(sid, None)
    _mem_meta.pop(sid, None)
    with cursor() as cur:
        if cur is None:
            _drop_cache(sid)
            return True
        try:
            cur.execute("DELETE FROM sessions WHERE session_id = %s", (sid,))
            cur.execute("DELETE FROM session_meta WHERE session_id = %s", (sid,))
        except Exception:  # noqa: BLE001
            logger.exception("删除会话失败：%s", sid)
            return False
    _drop_cache(sid)
    return True


def last_user_question(history: list[Message] | list[dict]) -> str | None:
    """历史上最近一条 user 内容；没有则 None。"""
    for msg in reversed(history or []):
        if msg.get("role") == "user" and (msg.get("content") or "").strip():
            return str(msg["content"]).strip()
    return None