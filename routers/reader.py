from __future__ import annotations

import logging
from pathlib import Path
from uuid import uuid4

from fastapi import APIRouter, Response
from fastapi.responses import JSONResponse

from book_view import (
    book_context,
    book_locate,
    book_section,
    book_text,
    book_toc,
    resolve_book_path,
)
from pdf_preview import page_count, preview_pdf, render_page
from routers.security import AUTHENTICATED
from store import load_chunks

router = APIRouter(dependencies=AUTHENTICATED)
logger = logging.getLogger(__name__)


def _read_failure(action: str, status: int = 500) -> JSONResponse:
    reference = uuid4().hex
    logger.error("资料读取失败 endpoint=%s status=%s error_id=%s", action, status, reference)
    message = "没有找到这份资料或对应段落。" if status == 404 else "暂时无法读取这份资料，请稍后重试。"
    return JSONResponse(
        {"ok": False, "error": message},
        status_code=status, headers={"X-Error-Id": reference},
    )


@router.get("/book/text")
def book_text_api(doc_id: str = ""):
    """全书连续正文（中栏/右栏同款阅读流）。"""
    name = (doc_id or "").strip()
    if not name:
        return JSONResponse(
            {"ok": False, "error": "请提供 doc_id（书名）。"},
            status_code=400,
        )
    try:
        return JSONResponse(book_text(name))
    except FileNotFoundError:
        return _read_failure("text", 404)
    except Exception:
        return _read_failure("text")


def _preview_source(doc_id: str) -> Path | None:
    """原件页来源：Office 用转好的 PDF，PDF 直接用原文件；其它格式没有。"""
    preview = preview_pdf(doc_id)
    if preview is not None:
        return preview
    src = resolve_book_path(doc_id)
    if src is not None and src.suffix.lower() == ".pdf":
        return src
    return None


@router.get("/book/pages")
def book_pages_api(doc_id: str = ""):
    """这本文档有没有“原件页”，一共几页。前端据此决定要不要显示「看原件」。"""
    name = (doc_id or "").strip()
    if not name:
        return JSONResponse(
            {"ok": False, "error": "请提供 doc_id（书名）。"}, status_code=400
        )
    src = _preview_source(name)
    if src is None:
        return JSONResponse({"ok": True, "pages": 0, "kind": "none"})
    src_book = resolve_book_path(name)
    kind = "pdf" if src_book and src_book.suffix.lower() == ".pdf" else "office"
    return JSONResponse({"ok": True, "pages": page_count(src), "kind": kind})


@router.get("/book/page")
def book_page_api(doc_id: str = "", page: int = 1, dpi: int = 110):
    """原件页图（PNG）：PDF 直接渲染；DOCX/PPTX 用 LibreOffice 转出的 PDF。"""
    name = (doc_id or "").strip()
    src = _preview_source(name) if name else None
    if src is None:
        return JSONResponse(
            {"ok": False, "error": "这本文档没有原件页。"}, status_code=404
        )
    png = render_page(src, page, dpi=dpi)
    if png is None:
        return JSONResponse(
            {"ok": False, "error": f"页号超出范围：{page}"}, status_code=404
        )
    return Response(
        content=png,
        media_type="image/png",
        headers={"Cache-Control": "private, max-age=600"},
    )


@router.get("/book/structure")
def book_structure_api(doc_id: str = "", page: int = 1):
    """当前页的结构文本：DOCX 合并表 / PPTX 原生图表；没有就返回空。"""
    name = (doc_id or "").strip()
    if not name:
        return JSONResponse(
            {"ok": False, "error": "请提供 doc_id（书名）。"}, status_code=400
        )
    src = resolve_book_path(name)
    if src is None:
        return JSONResponse({"ok": False, "error": "书库中没有这本书。"}, status_code=404)
    pdf = preview_pdf(name)
    if pdf is None and src.suffix.lower() == ".pdf":
        pdf = src
    try:
        from office_struct import structure_blocks

        blocks = structure_blocks(src, pdf, page)
    except Exception as exc:  # noqa: BLE001
        logger.exception("读取页面结构失败")
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=500)
    return JSONResponse({"ok": True, "page": page, "blocks": blocks})


@router.get("/book/locate")
def book_locate_api(doc_id: str = "", chunk_id: str = ""):
    """把检索切块落到全书连续正文的字符区间；供右侧跳转高亮。"""
    name = (doc_id or "").strip()
    cid = (chunk_id or "").strip()
    if not name or not cid:
        return JSONResponse(
            {"ok": False, "error": "请提供 doc_id 与 chunk_id。"},
            status_code=400,
        )
    try:
        return JSONResponse(book_locate(name, cid))
    except (FileNotFoundError, KeyError):
        return _read_failure("locate", 404)
    except Exception:
        return _read_failure("locate")


@router.get("/book")
def book_chunks(doc_id: str = ""):
    """兼容旧接口：仍返回检索切块列表（阅读请用 /book/text）。"""
    name = (doc_id or "").strip()
    if not name:
        return JSONResponse(
            {"ok": False, "error": "请提供 doc_id（书名）。"},
            status_code=400,
        )
    try:
        chunks = load_chunks()
    except FileNotFoundError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=404)
    ordered = [c for c in chunks if c.get("doc_id") == name]
    if not ordered:
        return JSONResponse(
            {"ok": False, "error": f"书库中没有「{name}」。"},
            status_code=404,
        )
    return JSONResponse(
        {
            "ok": True,
            "doc_id": name,
            "chunks": [
                {"id": c["id"], "page": c["page"], "text": c["text"]}
                for c in ordered
            ],
        }
    )


@router.get("/book/toc")
def book_toc_api(doc_id: str = ""):
    """阅读目录：章（EPUB）/ 页（PDF）/ 全文（TXT·MD）。"""
    name = (doc_id or "").strip()
    if not name:
        return JSONResponse(
            {"ok": False, "error": "请提供 doc_id（书名）。"},
            status_code=400,
        )
    try:
        return JSONResponse(book_toc(name))
    except FileNotFoundError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=404)
    except Exception as exc:
        logger.exception("读取目录失败")
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=500)


@router.get("/book/section")
def book_section_api(doc_id: str = "", section_id: str = ""):
    """阅读正文：连续章节/页，无检索切块 overlap。"""
    name = (doc_id or "").strip()
    sid = (section_id or "").strip()
    if not name or not sid:
        return JSONResponse(
            {"ok": False, "error": "请提供 doc_id 与 section_id。"},
            status_code=400,
        )
    try:
        return JSONResponse(book_section(name, sid))
    except FileNotFoundError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=404)
    except KeyError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=404)
    except Exception as exc:
        logger.exception("读取章节失败")
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=500)


@router.get("/book/context")
def book_context_api(doc_id: str = "", chunk_id: str = "", neighbor: int = 1):
    """右侧证据上下文：命中块 ± 邻块，不推动中间自由阅读位置。"""
    name = (doc_id or "").strip()
    cid = (chunk_id or "").strip()
    if not name or not cid:
        return JSONResponse(
            {"ok": False, "error": "请提供 doc_id 与 chunk_id。"},
            status_code=400,
        )
    try:
        n = max(0, min(int(neighbor), 3))
    except ValueError:
        n = 1
    try:
        return JSONResponse(book_context(name, cid, neighbor=n))
    except FileNotFoundError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=404)
    except KeyError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=404)
    except Exception as exc:
        logger.exception("读取证据上下文失败")
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=500)
