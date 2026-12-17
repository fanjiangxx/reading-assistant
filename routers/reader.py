from __future__ import annotations

import logging
from base64 import b64decode
from uuid import uuid4

from fastapi import APIRouter, Request, Response
from fastapi.responses import JSONResponse

from doc_catalog import Conflict
from job_state import Pending
from publication_intent import invalid_intent, mismatch, target_version
from published_book import LegacyLibrary, Selection, checked
from routers.library import _catalog, _denied, _legacy
from routers.security import AUTHENTICATED

router = APIRouter(dependencies=AUTHENTICATED)
_PRIVATE = {"Cache-Control": "private, no-store"}


def _read_failure(action, status):
    reference = uuid4().hex
    logging.getLogger(__name__).error("资料读取失败 endpoint=%s status=%s error_id=%s", action, status, reference)
    message = "没有找到这份资料或对应段落。" if status == 404 else "暂时无法读取这份资料，请稍后重试。"
    return JSONResponse({"ok": False, "error": message}, status_code=status,
                        headers={**_PRIVATE, "X-Error-Id": reference})


def _version(request):
    header = target_version(request)
    versions = request.query_params.getlist("version")
    if not versions:
        return header
    if len(versions) != 1 or header and header != versions[0]:
        raise ValueError
    return versions[0]


def _present(selection, receipt):
    if "absent" in receipt or receipt["data"] is None:
        return _read_failure(selection.part, 404)
    headers = {**_PRIVATE, "X-Document-Version": receipt["version"]}
    data = receipt["data"]
    if selection.part == "page":
        image = b64decode(data["png"], validate=True)
        if not image.startswith(b"\x89PNG\r\n\x1a\n"):
            raise Pending
        return Response(image, media_type="image/png", headers=headers)
    if selection.part not in {"pages", "structure"}:
        data = {"doc_id": selection.doc_id, **data}
    return JSONResponse({"ok": True, **data}, headers=headers)


def _read(request, doc_id, part, **fields):
    try:
        if any(not field.strip() for field in fields.values() if isinstance(field, str)):
            raise ValueError
        selection = Selection(part=part, doc_id=doc_id.strip(), version=_version(request), **fields)
    except ValueError:
        return invalid_intent()
    try:
        port, uid = _catalog(request)
        result = port.books(uid, reading=selection)
        return _present(selection, checked(selection, result))
    except PermissionError:
        return _denied()
    except Conflict:
        return mismatch()
    except LegacyLibrary:
        return _legacy()
    except (Pending, TypeError, ValueError):
        return _read_failure(part, 503)


@router.get("/book/text")
def book_text_api(request: Request, doc_id: str = ""):
    return _read(request, doc_id, "text")


@router.get("/book/pages")
def book_pages_api(request: Request, doc_id: str = ""):
    return _read(request, doc_id, "pages")


@router.get("/book/page")
def book_page_api(request: Request, doc_id: str = "", page: int = 1, dpi: int = 110):
    return _read(request, doc_id, "page", page=page, dpi=max(60, min(dpi, 200)))


@router.get("/book/structure")
def book_structure_api(request: Request, doc_id: str = "", page: int = 1):
    return _read(request, doc_id, "structure", page=page)


@router.get("/book/locate")
def book_locate_api(request: Request, doc_id: str = "", chunk_id: str = ""):
    return _read(request, doc_id, "locate", chunk_id=chunk_id.strip())


@router.get("/book")
def book_chunks(request: Request, doc_id: str = ""):
    return _read(request, doc_id, "chunks")


@router.get("/book/toc")
def book_toc_api(request: Request, doc_id: str = ""):
    return _read(request, doc_id, "toc")


@router.get("/book/section")
def book_section_api(request: Request, doc_id: str = "", section_id: str = ""):
    return _read(request, doc_id, "section", section_id=section_id.strip())


@router.get("/book/context")
def book_context_api(request: Request, doc_id: str = "", chunk_id: str = "", neighbor: int = 1):
    return _read(request, doc_id, "context", chunk_id=chunk_id.strip(), neighbor=max(0, min(neighbor, 3)))
