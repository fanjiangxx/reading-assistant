from typing import Annotated

from fastapi import APIRouter, Query, Request
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

import note_workspace as workspace
from notes_store import get_note, save_note, scan_notes, web_note_owner
from routers.security import AUTHENTICATED

router = APIRouter(dependencies=AUTHENTICATED)


def _failure(status: str, message: str, code: int):
    return JSONResponse({"ok": False, "status": status, "error": message}, status_code=code)


class NoteFeedback:
    """One operation or tutor turn. Only acknowledged writes yield a receipt."""

    notice = ""
    status = ""

    def save(self, writer, title, body, **metadata):
        if not body.strip():
            self.status, self.notice = "invalid", "笔记正文不能为空。"
            raise ValueError(self.notice)
        try:
            note = writer(title, body, **metadata)
        except FileExistsError:
            self.status, self.notice = "failed", "笔记保存失败，未能创建文件。"
            raise OSError(self.notice) from None
        except Exception:
            note = None
        if isinstance(note, dict) and note.get("id"):
            return note
        # The publisher may already have made the file visible before raising.
        self.status, self.notice = "unconfirmed", "笔记保存未确认，请先查看笔记列表，避免重复保存。"
        raise InterruptedError("Note save interrupted. " + self.notice)

    def list_titles(self, scan):
        try:
            result = scan(limit=20)
        except OSError:
            self.notice = "笔记读取失败，请稍后重试。"
            raise
        rows = result if isinstance(result, list) else result["notes"]
        lines = []
        if isinstance(result, list):
            lines.append("笔记列表范围未知。")
        else:
            if result["skipped"]:
                lines.append(f"已发现 {result['skipped']} 份笔记未能读取，原件保留。")
            if not result["complete"]:
                lines.append("目录未扫完，仅列出已读取的笔记。")
        lines.extend(f"- {n['id']} · {n['title']} · {n.get('created') or ''}" for n in rows)
        return "\n".join(lines) or "还没有笔记。"


@router.get("/notes")
def notes_list_api(request: Request, limit: int = 50):
    """P4：列出 data/notes 下的 Markdown 笔记。"""
    try:
        page = scan_notes(limit=limit, owner_id=web_note_owner(request.state.user["id"]))
    except OSError:
        return _failure("unavailable", "笔记列表读取失败，请稍后重试。", 503)
    return JSONResponse({"ok": True, **page})


@router.post("/notes")
async def notes_create_api(request: Request, payload: dict):
    """P4：主动保存一条 Markdown 笔记（Obsidian 可开）。"""
    if not isinstance(payload, dict):
        return _failure("invalid", "需要 JSON 对象。", 400)
    if "op_id" in payload:
        return await run_in_threadpool(write_entry, request, payload, None)
    title = str(payload.get("title") or "").strip()
    body = str(payload.get("body") or "").strip()
    doc_id = str(payload.get("doc_id") or "").strip() or None
    source = str(payload.get("source") or "user").strip() or "user"
    owner = web_note_owner(request.state.user["id"])
    feedback = NoteFeedback()
    try:
        note = feedback.save(save_note, title, body, doc_id=doc_id, source=source, owner_id=owner)
    except (ValueError, OSError):
        return _failure(feedback.status, feedback.notice, 400 if feedback.status == "invalid" else 500)
    return JSONResponse({"ok": True, "note": note})


@router.get("/notes/{note_id}")
def notes_get_api(request: Request, note_id: str):
    """P4：读取单条笔记全文。"""
    try:
        owner = web_note_owner(request.state.user["id"])
        if request.headers.get("X-Note-Reader"):
            if request.headers["X-Note-Reader"] != str(owner):
                return _failure("unavailable", "账号已切换，请刷新。", 409)
            data = workspace.detail(owner, note_id, "", False)
            if data["note"]["trashed"]:
                raise KeyError
            return JSONResponse({"ok": True, **data}, headers={"Cache-Control": "no-store"})
        return JSONResponse({"ok": True, "note": get_note(note_id, owner_id=owner)})
    except KeyError:
        return _failure("missing", "这份笔记不存在或无法读取。", 404)
    except OSError:
        return _failure("unavailable", "笔记读取失败，请稍后重试。", 503)


@router.get("/notebook")
def notebook_api(request: Request, reader: int, note_id: str = "", version: str = "", history: bool = False,
                 q: str = "", tag: str = "", book: str = "", trash: bool = False, sort: str = "updated",
                 offset: Annotated[int, Query(ge=0)] = 0):
    owner = web_note_owner(request.state.user["id"])
    if reader != owner:
        return _failure("unavailable", "账号已切换，请刷新。", 409)
    try:
        if note_id:
            data = workspace.detail(owner, note_id, version, history, offset)
        else:
            data = workspace.browse(owner, q, tag, book, trash, sort, offset)
        return JSONResponse({"ok": True, **data}, headers={"Cache-Control": "no-store"})
    except KeyError:
        return _failure("missing", "未找到这份笔记或版本。", 404)
    except ValueError:
        return _failure("invalid", "请检查查询条件。", 400)
    except OSError:
        return _failure("unavailable", "暂时无法读取笔记。", 503)


@router.post("/notes/{note_id}")
def write_entry(request: Request, payload: dict, note_id: str):
    owner = web_note_owner(request.state.user["id"])
    try:
        change = workspace.Mutation.model_validate(payload)
        note = workspace.commit(owner, note_id, change)
        return JSONResponse({"ok": True, "note": note}, headers={"Cache-Control": "no-store"})
    except workspace.Conflict:
        return _failure("conflict", "这份笔记已更改，请先查看最新版。", 409)
    except KeyError:
        return _failure("missing", "笔记或历史版本不可用。", 404)
    except ValueError:
        return _failure("invalid", "请检查笔记内容、标签或登录账号。", 400)
    except OSError:
        return _failure("unconfirmed", "保存未确认，请重试。", 503)
