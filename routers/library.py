from __future__ import annotations

import logging
import re
import time
from collections import Counter
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, File, Request, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse

import cache
import doc_store
import job_queue
import publication_intent as intent
from doc_catalog import Conflict
from ingest_pdf import list_data_files
from job_state import Pending, public_job, valid_id
from pdf_preview import remove_preview
from publication_access import MAX_UPLOAD_BYTES, PublicationAccess
from publication_port import NotSent
from published_book import LegacyLibrary
from reindex import index_upload, remove_document
from routers.security import AUTHENTICATED
from store import load_chunks
from upload_stage import UploadStage

router = APIRouter(dependencies=AUTHENTICATED)
logger = logging.getLogger(__name__)
_ROOT = Path(__file__).resolve().parents[1]


_UPLOAD_DIR = _ROOT / "data" / "uploads"
_ALLOWED_UPLOAD = {".pdf", ".txt", ".md", ".markdown", ".epub", ".docx", ".pptx"}
_DEFERRED_UPLOAD = {".mobi", ".azw", ".azw3"}
_SAFE_NAME = re.compile(r"[^\w.\u4e00-\u9fff\-]+", re.UNICODE)


def _catalog(request):
    user = getattr(request.state, "user", None)
    uid = user.get("id") if isinstance(user, dict) else None
    if hasattr(request.state, "bind_publications"):
        bind = request.state.bind_publications
        if bind is None:
            raise NotSent
        port = bind(uid, getattr(request.state, "publication_identity", None))
    else:
        port = getattr(request.app.state, "publications", None)
    if not isinstance(port, PublicationAccess):
        raise NotSent
    if type(uid) is not int or uid <= 0:
        raise PermissionError
    return port, uid


def _denied():
    return JSONResponse({"ok": False, "error": "当前账号无权操作这份资料。"}, status_code=403)


def _legacy():
    return JSONResponse({"ok": False, "error": "书库尚未完成迁移，暂不可用。"}, status_code=503)


def _versioned_library(request):
    try:
        port, uid = _catalog(request)
        if request.query_params.getlist("versions") == ["1"]:
            listing = port.books(uid, versions=True)
        else:
            listing = {"books": port.books(uid)}
        return JSONResponse({"ok": True, **listing}, headers={"X-Cache": "MISS", "Cache-Control": "no-store"})
    except PermissionError:
        return _denied()
    except LegacyLibrary:
        return _legacy()
    except Pending:
        return JSONResponse({"ok": False, "error": "书库暂时不可用。"}, status_code=503)


@router.get("/library")
def library(request: Request = None):
    """侧栏书库：优先读 MySQL 元数据；库里没有的现场回填；无库时纯扫描。"""
    if request is not None:
        return _versioned_library(request)
    cached = cache.get_json(cache.LIBRARY_KEY)
    if isinstance(cached, dict) and cached.get("ok"):
        cache.bump("lib_hit")
        return JSONResponse(cached, headers={"X-Cache": "HIT"})
    cache.bump("lib_miss")
    data_root = _ROOT / "data"
    meta = doc_store.rows()
    try:
        # 每本书的真实块数以切块缓存为准（库里的数只作历史记录）。
        counts = Counter(c.get("doc_id") for c in load_chunks())
    except Exception:  # noqa: BLE001
        counts = Counter()
    books = []
    for path in list_data_files(data_root):
        try:
            rel = path.relative_to(data_root).as_posix()
        except ValueError:
            rel = path.name
        try:
            size = path.stat().st_size
        except OSError:
            size = 0
        n_chunks = counts.get(path.name, 0)
        row = meta.get(path.name)
        if row is None or not row.get("chunk_count"):
            # 老数据首次上库 / 库里的数过期：按实际块数补登记。
            doc_store.record(path.name, path.name, path.suffix.lower(), size, n_chunks)
            row = {"chunk_count": n_chunks, "updated_at": ""}
        books.append(
            {
                "name": path.name,
                "path_rel": rel,
                "suffix": path.suffix.lower(),
                "size": size,
                "chunk_count": n_chunks or row.get("chunk_count", 0),
                "updated_at": row.get("updated_at", ""),
            }
        )
    payload = {"ok": True, "books": books}
    if cache.set_json(cache.LIBRARY_KEY, payload, cache.library_ttl()):
        cache.bump("lib_set")
    return JSONResponse(payload, headers={"X-Cache": "MISS"})


def _library_delete_impl(doc_id: str, request=None) -> JSONResponse:
    """删书共用实现（DELETE 与 POST 同逻辑）。"""
    name = (doc_id or "").strip()
    if not name:
        return JSONResponse(
            {"ok": False, "error": "请提供 doc_id（书名）。"},
            status_code=400,
        )
    if request is not None:
        try:
            key, expected = intent.intent_job(request), intent.target_version(request)
        except ValueError:
            return intent.invalid_intent()
        try:
            port, uid = _catalog(request)
            if not key or not expected:
                return intent.mismatch()
            revision = port.remove(uid, key, name, expected=expected)
            if revision is None:
                return JSONResponse({"ok": False, "error": "书库中没有这份资料。"}, status_code=404)
            return JSONResponse(dict(ok=True, doc_id=name, job_id=key, revision=revision,
                                     removed_file=False, mode="remove"))
        except PermissionError:
            return _denied()
        except Conflict:
            return intent.mismatch()
        except LegacyLibrary:
            return _legacy()
        except NotSent:
            return _not_sent("删除")
        except Pending:
            return _pending(key, "暂时无法确认删除结果，请稍后用原任务号查询，请勿重复删除。")
    t0 = time.perf_counter()
    try:
        info = remove_document(name)
        remove_preview(name)  # 原件页缓存一并清
        doc_store.delete(name)  # 元数据一并清；无库时是空操作
        logger.info(
            "删书完成 doc_id=%s 用时=%.1fs 删块=%s 剩余块=%s",
            name,
            time.perf_counter() - t0,
            info.get("deleted_chunks"),
            info.get("chunks"),
        )
    except FileNotFoundError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=404)
    except ValueError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=400)
    except Exception as exc:
        logger.exception("删书失败")
        return JSONResponse(
            {"ok": False, "error": f"删除失败：{exc}"},
            status_code=500,
        )
    return JSONResponse({"ok": True, **info})


@router.delete("/library")
def library_delete(doc_id: str = "", request: Request = None):
    """从书库删除一本书：磁盘文件 + 向量块 + BM25 刷新。"""
    return _library_delete_impl(doc_id, request)


@router.post("/library/delete")
def library_delete_post(doc_id: str = "", request: Request = None):
    """与 DELETE /library 相同；给前端稳妥走 POST，避免个别环境拦 DELETE。"""
    return _library_delete_impl(doc_id, request)


def _safe_filename(name: str) -> str:
    base = Path(name or "book").name
    cleaned = _SAFE_NAME.sub("_", base).strip("._") or "book"
    return cleaned[:180]


def _not_sent(action: str) -> JSONResponse:
    return JSONResponse(
        {"ok": False, "sent": False, "error": f"书库服务暂时不可用，本次{action}请求未送出。"},
        status_code=503,
        headers={"Cache-Control": "no-store"},
    )


def _pending(job_id: str | None, message: str = "暂时无法确认导入状态，请稍后用原任务号查询，无需重复上传。") -> JSONResponse:
    body = {"ok": False, "retryable": True, "error": message}
    if job_id:
        body["job_id"] = job_id
    return JSONResponse(body, status_code=503, headers={"Retry-After": "2", "Cache-Control": "no-store"})


def _conflict(job_id):
    return JSONResponse({"ok": False, "job_id": job_id, "error": "未能发布，请核对资料和当前版本。"},
                        status_code=409)


@router.get("/upload/status")
def upload_status_api(job_id: str = "", request: Request = None):
    try:
        key = intent.intent_job(request)
    except ValueError:
        return intent.invalid_intent()
    if job_id and key and key != job_id:
        return intent.mismatch()
    if not valid_id(job_id or key):
        return JSONResponse({"ok": False, "error": "请提供有效的任务号。"}, status_code=400)
    try:
        if request is not None:
            port, uid = _catalog(request)
            job = intent.detailed_job(port, uid, key) if key else port.status(uid, job_id)
        else:
            row = job_queue.get_job(job_id)
            job = None if row is None else public_job(job_id, row)
        if job is None:
            return JSONResponse({"ok": False, "error": "任务不存在或已过期。"}, status_code=404)
        return JSONResponse({"ok": True, "job": job}, headers={"Cache-Control": "no-store"})
    except PermissionError:
        return _denied()
    except Pending:
        if not job_id:
            return _pending(None, "暂时无法确认任务状态，请稍后再查。")
        return _pending(job_id, "暂时无法确认任务状态，请稍后用原任务号查询。")


def _upload_format_error(suffix: str) -> JSONResponse | None:
    if suffix in _DEFERRED_UPLOAD:
        return JSONResponse(
            {
                "ok": False,
                "error": "本版暂不支持 MOBI/AZW3。请先用 PDF、TXT、MD、EPUB、DOCX 或 PPTX。",
            },
            status_code=400,
        )
    if suffix not in _ALLOWED_UPLOAD:
        return JSONResponse(
            {
                "ok": False,
                "error": "不支持的格式。请上传 PDF / TXT / MD / EPUB / DOCX / PPTX。",
            },
            status_code=400,
        )
    return None


def _submit(request, key, name, data, expected):
    try:
        port, uid = _catalog(request)
        if not key:
            return intent.mismatch()
        job = port.upload(uid, key, name, data, expected=expected or "")
        if job["status"] in {"queued", "running"}:
            return JSONResponse(dict(ok=True, job_id=key, status=job["status"], doc_id=name,
                                     filename=name, message="已进入后台索引队列。"), status_code=202)
        if job["status"] == "failed":
            return _conflict(key)
        if job["status"] in {"superseded", "deleted"}:
            return JSONResponse(dict(ok=False, **job), status_code=409)
        if job["status"] != "ready" or job.get("availability") != "available":
            raise Pending
        return JSONResponse(dict(ok=True, **job))
    except PermissionError:
        return _denied()
    except Conflict:
        return intent.mismatch()
    except LegacyLibrary:
        return _legacy()
    except NotSent:
        return _not_sent("上传")
    except Pending:
        return _pending(key)


@router.post("/upload")
async def upload_book(file: Annotated[UploadFile, File()], request: Request = None):
    """导入一本书到 data/uploads/，并增量写入向量库（不重嵌全书）。"""
    raw_name = file.filename or ""
    suffix = Path(raw_name).suffix.lower()
    unsupported = _upload_format_error(suffix)
    if unsupported:
        return unsupported
    dest_name = _safe_filename(raw_name)
    if not dest_name.lower().endswith(suffix):
        dest_name += suffix
    dest = _UPLOAD_DIR / dest_name
    try:
        key, expected = intent.intent_job(request), intent.target_version(request)
    except ValueError:
        return intent.invalid_intent()
    job_id = None
    try:
        data = await file.read(MAX_UPLOAD_BYTES + 1)
        if not data:
            return JSONResponse({"ok": False, "error": "文件是空的。"}, status_code=400)
        if len(data) > MAX_UPLOAD_BYTES:
            return JSONResponse(
                {
                    "ok": False,
                    "error": "文件超过 50MB 上限，请拆分或压缩后再传。",
                },
                status_code=413,
            )
        if request is not None:
            return await run_in_threadpool(_submit, request, key, dest_name, data, expected)
        job_id = job_queue.new_job_id()
        _UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
        stage = await run_in_threadpool(UploadStage.create, dest, job_id, data)
        if job_queue.enqueue(job_id, dest, dest.name, stage=stage.receipt()):
            logger.info("上传已入队 %s", job_id)
            return JSONResponse(
                {
                    "ok": True,
                    "job_id": job_id,
                    "status": "queued",
                    "filename": dest_name,
                    "doc_id": dest.name,
                    "message": "已进入后台索引队列。",
                },
                status_code=202,
            )

        info = await _index_upload(stage, suffix, len(data))
    except job_queue.EnqueueUnknown:
        logger.warning("上传入队结果未确认：%s", job_id)
        return _pending(job_id)
    except Exception:
        logger.warning("上传或增量索引未完成 %s", job_id)
        return JSONResponse(
            {"ok": False, "error": "导入失败，请核对文件后重试。"},
            status_code=500,
        )
    return JSONResponse(
        {
            "ok": True,
            "job_id": None,
            "status": "ready",
            "filename": dest_name,
            "doc_id": info.get("doc_id"),
            "chunks": info["chunks"],
            "added_chunks": info.get("added_chunks"),
            "mode": "sync-fallback",
            "docs": info["docs"],
        }
    )


async def _index_upload(stage: UploadStage, suffix: str, size: int) -> dict:
    dest = stage.dest
    # Redis 不可用：退回同步索引，保证上传仍能完成（会阻塞本次请求）。
    # 必须丢线程池：在 async 路由里直接跑嵌入会冻结事件循环，整站 SSE 一起卡。
    logger.warning("上传队列不可用，退回同步索引")
    t0 = time.perf_counter()
    info = await run_in_threadpool(index_upload, stage)
    logger.info(
        "导入完成 用时=%.1fs 新增块=%s 全库块=%s",
        time.perf_counter() - t0,
        info.get("added_chunks"),
        info.get("chunks"),
    )
    try:
        doc_store.record(
            dest.name,
            dest.name,
            suffix,
            size,
            int(info.get("added_chunks") or info.get("chunks", 0)),
        )
    except Exception:  # noqa: BLE001
        logger.warning("资料已索引，附加登记未完成")
    return info
