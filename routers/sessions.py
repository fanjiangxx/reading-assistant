from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from cite_check import CITE_RE, strip_cite_note
from routers.security import AUTHENTICATED, require_session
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


@router.post("/session/clear")
def session_clear(session_id: str = ""):
    """清空多轮会话（前端「新会话」）。"""
    clear(session_id)
    return JSONResponse({"ok": True})


@router.get("/sessions")
def sessions_list_api(request: Request, doc_id: str = ""):
    """某本书下的会话列表（按最近活跃排序）。"""
    rows = list_sessions(doc_id, owner_id=request.state.user["id"])
    return JSONResponse({"ok": True, "sessions": rows})


@router.post("/sessions/new")
def sessions_new_api(request: Request, doc_id: str = ""):
    """新建一个空会话（挂在某本书下），点了立刻出现在侧栏。"""
    sid = create_session(doc_id, owner_id=request.state.user["id"])
    if not sid:
        return JSONResponse(
            {"ok": False, "error": "请提供 doc_id（书名）。"},
            status_code=400,
        )
    return JSONResponse({"ok": True, "session_id": sid})


@router.get("/sessions/messages")
def sessions_messages_api(session_id: str = "", doc_id: str = ""):
    """回看某个会话的完整消息（不截断）。

    旧消息没有存 hits：用回答里的出处反查切块，尽量把引用证据补回来。
    """
    msgs = session_messages(session_id)
    return JSONResponse(
        {"ok": True, "messages": _backfill_message_hits(msgs, doc_id)}
    )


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
    if want:
        chunks = [c for c in chunks if str(c.get("doc_id") or "") == want]
    by_id = {str(c.get("id") or ""): c for c in chunks}
    by_tail: dict[str, list[dict]] = {}
    for c in chunks:
        tail = str(c.get("id") or "").rsplit("_", 1)[-1]
        by_tail.setdefault(tail, []).append(c)
    messages = list(messages)
    for index, msg in enumerate(messages):
        if msg.get("role") != "assistant" or msg.get("hits"):
            continue
        body = strip_cite_note(msg.get("content") or "")
        found: list[dict] = []
        seen: set[str] = set()
        for m in CITE_RE.finditer(body):
            cid = m.group(1).strip()
            hit = by_id.get(cid)
            if hit is None:
                cands = by_tail.get(cid.rsplit("_", 1)[-1], [])
                if len(cands) == 1:
                    hit = cands[0]
            if not hit:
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
def sessions_rename_api(request: Request, payload: dict):
    sid = payload.get("session_id", "")
    require_session(request.state.user, sid)
    ok = rename_session(sid, payload.get("title", ""))
    return JSONResponse({"ok": ok})


@router.post("/sessions/delete")
def sessions_delete_api(session_id: str = ""):
    return JSONResponse({"ok": delete_session(session_id)})
