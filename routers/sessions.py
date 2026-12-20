from __future__ import annotations

from functools import wraps

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from cite_check import CITE_RE, find_cite_hit, strip_cite_note
from routers.security import AUTHENTICATED, require_session
from session_backend import SessionError, storage
from session_store import (
    clear,
    create_session,
    delete_session,
    list_sessions,
    rename_session,
)
from session_store import messages as session_messages
from store import load_chunks

router = APIRouter(dependencies=AUTHENTICATED)


def _receipt(operation):
    @wraps(operation)
    def respond(*args, **kwargs):
        try:
            result = operation(*args, **kwargs)
        except SessionError as exc:
            return JSONResponse(exc.payload(), status_code=exc.code)
        return JSONResponse({"ok": True, "storage": storage(), **result})

    return respond


@router.post("/session/clear")
@_receipt
def session_clear(request: Request, session_id: str = "", doc_id: str = ""):
    clear(session_id, owner_id=request.state.user["id"], doc_id=doc_id)
    return {}


@router.get("/sessions")
@_receipt
def sessions_list_api(request: Request, doc_id: str = ""):
    if not doc_id.strip():
        raise SessionError("invalid")
    rows = list_sessions(doc_id, owner_id=request.state.user["id"])
    return {"sessions": rows}


@router.post("/sessions/new")
@_receipt
def sessions_new_api(request: Request, doc_id: str = ""):
    sid = create_session(doc_id, owner_id=request.state.user["id"])
    return {"session_id": sid}


@router.get("/sessions/messages")
@_receipt
def sessions_messages_api(request: Request, session_id: str = "", doc_id: str = ""):
    if not session_id.strip():
        raise SessionError("invalid")
    msgs = session_messages(session_id, doc_id=doc_id, require=True, owner_id=request.state.user["id"])
    return {"messages": _backfill_message_hits(msgs, doc_id)}


def _backfill_message_hits(
    messages: list[dict], doc_id: str | None = None
) -> list[dict]:
    """给没有 hits 的旧 assistant 消息补「被引用的切块」，只读、不写库。"""
    need = any(
        m.get("role") == "assistant" and not m.get("hits") for m in messages
    )
    if not need:
        return messages
    try:
        chunks = load_chunks()
    except Exception:  # noqa: BLE001
        return messages
    want = (doc_id or "").strip()
    by_tail: dict[str, list[dict]] = {}
    for chunk in chunks:
        tail = str(chunk.get("id") or "").rsplit("_", 1)[-1]
        by_tail.setdefault(tail, []).append(chunk)
    messages = list(messages)
    for index, msg in enumerate(messages):
        if msg.get("role") != "assistant" or msg.get("hits"):
            continue
        body = strip_cite_note(msg.get("content") or "")
        found: list[dict] = []
        seen: set[str] = set()
        for m in CITE_RE.finditer(body):
            cid = m.group(1).strip()
            hit, _ = find_cite_hit(cid, by_tail.get(cid.rsplit("_", 1)[-1], []))
            if not hit or str(hit.get("page")) != m.group(2):
                continue
            if want and hit.get("doc_id") != want:
                continue
            hid = str(hit.get("id") or "")
            if not hid or hid in seen:
                continue
            seen.add(hid)
            found.append(
                {
                    "id": hid,
                    "doc_id": hit.get("doc_id"),
                    "page": hit.get("page"),
                    "text": hit.get("text") or "",
                }
            )
        if found:
            meta = {**(msg.get("meta") or {}), "hits_source": "citations"}
            messages[index] = {**msg, "hits": found, "meta": meta}
    return messages


@router.post("/sessions/rename")
@_receipt
def sessions_rename_api(request: Request, payload: dict):
    sid = payload.get("session_id", "")
    require_session(request.state.user, sid)
    doc_id = payload.get("doc_id", "")
    if not isinstance(doc_id, str):
        raise SessionError("invalid")
    rename_session(
        sid,
        payload.get("title"),
        owner_id=request.state.user["id"],
        doc_id=doc_id.strip(),
    )
    return {}


@router.post("/sessions/delete")
@_receipt
def sessions_delete_api(request: Request, session_id: str = "", doc_id: str = ""):
    delete_session(session_id, owner_id=request.state.user["id"], doc_id=doc_id)
    return {}
