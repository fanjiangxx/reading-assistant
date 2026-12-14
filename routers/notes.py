import logging

from fastapi import APIRouter
from fastapi.responses import JSONResponse

from notes_store import get_note, list_notes, save_note
from routers.security import AUTHENTICATED

router = APIRouter(dependencies=AUTHENTICATED)
logger = logging.getLogger(__name__)


@router.get("/notes")
def notes_list_api(limit: int = 50):
    """P4：列出 data/notes 下的 Markdown 笔记。"""
    try:
        n = max(1, min(int(limit), 200))
    except ValueError:
        n = 50
    return JSONResponse({"ok": True, "notes": list_notes(limit=n)})


@router.post("/notes")
async def notes_create_api(payload: dict):
    """P4：主动保存一条 Markdown 笔记（Obsidian 可开）。"""
    if not isinstance(payload, dict):
        return JSONResponse({"ok": False, "error": "需要 JSON 对象。"}, status_code=400)
    title = str(payload.get("title") or "").strip()
    body = str(payload.get("body") or "").strip()
    doc_id = str(payload.get("doc_id") or "").strip() or None
    source = str(payload.get("source") or "user").strip() or "user"
    try:
        note = save_note(title, body, doc_id=doc_id, source=source)
    except ValueError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)
    except Exception as exc:
        logger.exception("保存笔记失败")
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=500)
    return JSONResponse({"ok": True, "note": note})


@router.get("/notes/{note_id}")
def notes_get_api(note_id: str):
    """P4：读取单条笔记全文。"""
    try:
        return JSONResponse({"ok": True, "note": get_note(note_id)})
    except KeyError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=404)
