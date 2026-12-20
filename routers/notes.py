from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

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
        return JSONResponse({"ok": True, "note": get_note(note_id, owner_id=web_note_owner(request.state.user["id"]))})
    except KeyError:
        return _failure("missing", "这份笔记不存在或无法读取。", 404)
    except OSError:
        return _failure("unavailable", "笔记读取失败，请稍后重试。", 503)
