from __future__ import annotations

import logging
import re
import time
from collections import Counter
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, File, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse

import cache
import doc_store
import job_queue
from file_guard import backup_existing, restore_backup
from ingest_pdf import list_data_files
from pdf_preview import remove_preview
from reindex import remove_document, upsert_document
from routers.security import AUTHENTICATED
from store import load_chunks

router = APIRouter(dependencies=AUTHENTICATED)
logger = logging.getLogger(__name__)
_ROOT = Path(__file__).resolve().parents[1]


_UPLOAD_DIR = _ROOT / "data" / "uploads"
_ALLOWED_UPLOAD = {".pdf", ".txt", ".md", ".markdown", ".epub", ".docx", ".pptx"}
_DEFERRED_UPLOAD = {".mobi", ".azw", ".azw3"}
# 单文件上限：整份文件会进内存一次，太大既撑爆容器也会把磁盘写满。
_MAX_UPLOAD_BYTES = 50 * 1024 * 1024
_SAFE_NAME = re.compile(r"[^\w.\u4e00-\u9fff\-]+", re.UNICODE)


@router.get("/library")
def library():
    """侧栏书库：优先读 MySQL 元数据；库里没有的现场回填；无库时纯扫描。"""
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


def _library_delete_impl(doc_id: str) -> JSONResponse:
    """删书共用实现（DELETE 与 POST 同逻辑）。"""
    name = (doc_id or "").strip()
    if not name:
        return JSONResponse(
            {"ok": False, "error": "请提供 doc_id（书名）。"},
            status_code=400,
        )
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
def library_delete(doc_id: str = ""):
    """从书库删除一本书：磁盘文件 + 向量块 + BM25 刷新。"""
    return _library_delete_impl(doc_id)


@router.post("/library/delete")
def library_delete_post(doc_id: str = ""):
    """与 DELETE /library 相同；给前端稳妥走 POST，避免个别环境拦 DELETE。"""
    return _library_delete_impl(doc_id)


def _safe_filename(name: str) -> str:
    base = Path(name or "book").name
    cleaned = _SAFE_NAME.sub("_", base).strip("._") or "book"
    return cleaned[:180]


@router.get("/upload/status")
def upload_status_api(job_id: str = ""):
    """P1：轮询上传/索引任务状态；不暴露服务器路径。"""
    job = job_queue.get_job(job_id)
    if not job:
        return JSONResponse(
            {"ok": False, "error": "任务不存在或已过期。"},
            status_code=404,
        )

    def _int(key: str) -> int:
        try:
            return int(job.get(key) or 0)
        except (TypeError, ValueError):
            return 0

    return JSONResponse(
        {
            "ok": True,
            "job": {
                "job_id": (job_id or "").strip(),
                "status": job.get("status") or "queued",
                "filename": job.get("filename") or "",
                "doc_id": job.get("doc_id") or "",
                "chunks": _int("chunks"),
                "total_chunks": _int("total_chunks"),
                "mode": job.get("mode") or "",
                "error": job.get("error") or "",
                "created_at": _int("created_at"),
                "updated_at": _int("updated_at"),
            },
        }
    )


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
                "error": f"不支持的格式 {suffix or '(无后缀)'}。请上传 PDF / TXT / MD / EPUB / DOCX / PPTX。",
            },
            status_code=400,
        )
    return None


@router.post("/upload")
async def upload_book(file: Annotated[UploadFile, File()]):
    """导入一本书到 data/uploads/，并增量写入向量库（不重嵌全书）。"""
    raw_name = file.filename or ""
    suffix = Path(raw_name).suffix.lower()
    unsupported = _upload_format_error(suffix)
    if unsupported:
        return unsupported
    _UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    dest_name = _safe_filename(raw_name)
    if not dest_name.lower().endswith(suffix):
        dest_name += suffix
    dest = _UPLOAD_DIR / dest_name
    tmp = dest.with_name(dest.name + ".part")
    try:
        data = await file.read(_MAX_UPLOAD_BYTES + 1)
        if not data:
            return JSONResponse({"ok": False, "error": "文件是空的。"}, status_code=400)
        if len(data) > _MAX_UPLOAD_BYTES:
            return JSONResponse(
                {
                    "ok": False,
                    "error": "文件超过 50MB 上限，请拆分或压缩后再传。",
                },
                status_code=413,
            )
        tmp.write_bytes(data)
        backup_existing(dest)
        tmp.replace(dest)

        job_id = job_queue.new_job_id()
        if job_queue.enqueue(job_id, dest, dest.name):
            logger.info(
                "上传入队 job_id=%s doc_id=%s bytes=%s",
                job_id,
                dest.name,
                len(data),
            )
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

        info = await _index_upload(dest, suffix, len(data))
    except Exception as exc:
        logger.exception("上传或增量索引失败")
        try:
            tmp.unlink(missing_ok=True)
            restore_backup(dest)  # 索引失败时把同名旧书还原，别把好书顶掉
        except OSError:
            logger.warning("失败后清理/还原文件出错：%s", dest)
        return JSONResponse(
            {"ok": False, "error": f"导入失败：{exc}"},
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


async def _index_upload(dest: Path, suffix: str, size: int) -> dict:
    # Redis 不可用：退回同步索引，保证上传仍能完成（会阻塞本次请求）。
    # 必须丢线程池：在 async 路由里直接跑嵌入会冻结事件循环，整站 SSE 一起卡。
    logger.warning("上传队列不可用，退回同步索引：%s", dest.name)
    t0 = time.perf_counter()
    info = await run_in_threadpool(upsert_document, dest)
    logger.info(
        "导入完成 doc_id=%s 用时=%.1fs 新增块=%s 全库块=%s",
        dest.name,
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
        logger.exception("登记 documents 失败（不影响上传成功）")
    return info
