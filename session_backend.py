"""会话存储的事务边界和对外回执。"""

from contextlib import contextmanager, nullcontext
from dataclasses import dataclass
from threading import Lock, RLock
from weakref import WeakValueDictionary

import db

_ERRORS = {
    "unavailable": (503, "暂时无法读取会话，请稍后刷新。"),
    "unconfirmed": (503, "保存结果尚未确认，请先刷新核对。"),
    "failed": (503, "会话操作未完成，请稍后重试。"),
    "missing": (404, "找不到该会话，请刷新后重新选择。"),
    "invalid": (400, "请检查会话、书名或标题。"),
}


class SessionError(RuntimeError):
    def __init__(self, status):
        self.status = status
        self.code, message = _ERRORS[status]
        super().__init__(message)

    def payload(self):
        return {"ok": False, "status": self.status, "error": str(self)}


@dataclass(frozen=True)
class TurnAnchor:
    doc_id: str
    user: int | list


def session_document(stored, requested, history, explicit_scope):
    if stored and requested and requested != stored:
        if not explicit_scope or history is None or history:
            raise SessionError("missing")
    return stored or requested


def storage():
    return "memory" if db.mode() == "off" else "mysql"


def cursor():
    return nullcontext() if storage() == "memory" else db.transaction()


_memory_locks = WeakValueDictionary()
_registry = Lock()


def _local_lock(sid):
    with _registry:
        return _memory_locks.setdefault(sid, RLock())


@contextmanager
def access(factory, sid="", *, write=False):
    local = storage() == "memory"
    try:
        with factory() as cur:
            if cur is None and not local:
                raise SessionError("unavailable")
            with _local_lock(sid) if local else nullcontext():
                yield cur
    except SessionError:
        raise
    except db.CommitUnknown as exc:
        raise SessionError("unconfirmed" if write else "unavailable") from exc
    except db.TransactionUnavailable as exc:
        raise SessionError("unavailable") from exc
    except Exception as exc:
        if local:
            raise
        raise SessionError("failed" if write else "unavailable") from exc


def lock_session(cur, sid, doc_id, *, parent=None):
    cur.execute(
        "SELECT doc_id FROM session_meta WHERE session_id = CAST(%s AS BINARY) FOR UPDATE",
        (sid,),
    )
    row = cur.fetchone()
    if not row or (doc_id and row[0] and row[0] != doc_id):
        raise SessionError("missing")
    if parent is not None:
        cur.execute(
            "SELECT id FROM sessions WHERE session_id = CAST(%s AS BINARY) "
            "AND id = %s AND role = 'user' FOR UPDATE",
            (sid, parent),
        )
        if not cur.fetchone():
            raise SessionError("missing")
    return row[0]


def record(cur, sid, role, text, doc_id, title, hits, meta):
    cur.execute(
        "INSERT INTO sessions (session_id, role, content, hits, meta) VALUES (%s, %s, %s, %s, %s)",
        (sid, role, text, hits, meta),
    )
    key = getattr(cur, "lastrowid", None)
    cur.execute(
        "UPDATE session_meta SET doc_id = IF(doc_id = '', %s, doc_id), "
        "title = IF(title = '', %s, title), updated_at = CURRENT_TIMESTAMP "
        "WHERE session_id = CAST(%s AS BINARY)",
        (doc_id, title, sid),
    )
    return key
