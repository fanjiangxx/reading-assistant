"""网页入口：首页 + 流式问答。评测请用 eval/run_baseline.py。"""

from __future__ import annotations

import logging
import os
import re
import time
from collections import Counter
from contextlib import nullcontext
from pathlib import Path

from dotenv import load_dotenv
from fastapi import FastAPI, File, Request, Response, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import EventSourceResponse, HTMLResponse, JSONResponse
from fastapi.sse import ServerSentEvent
from langsmith import trace as ls_trace

import cache
import doc_store
import job_queue
import metrics
import rate_limit
import auth
from book_view import (
    book_context,
    book_locate,
    book_section,
    book_text,
    book_toc,
    resolve_book_path,
)
from pdf_preview import page_count, preview_pdf, remove_preview, render_page
from db import status as db_status
from ingest_pdf import list_data_files
from notes_store import get_note, list_notes, save_note
from cite_check import CITE_RE, apply_cite_guard, strip_cite_note
from observability import langsmith_tracing_on, log_langsmith_status
from pipeline import REFUSE_NO_HIT, begin_ask
from reindex import backup_existing, remove_document, restore_backup, upsert_document
from session_store import (
    append,
    clear,
    create_session,
    delete_session,
    get,
    list_sessions,
    rename_session,
    session_exists,
)
from session_store import messages as session_messages
from store import load_chunks
from tutor_agent import stream_tutor

_ROOT = Path(__file__).resolve().parent
# 必须在首次 LLM/Agent 调用前把 .env 灌进 os.environ（含 LANGSMITH_*）
load_dotenv(_ROOT / ".env", override=True)
logger = logging.getLogger(__name__)
_PUBLIC_DOCS = (os.getenv("FINRAG_PUBLIC_DOCS") or "").strip().lower() in {
    "1",
    "true",
    "yes",
}
app = FastAPI(
    title="FinRAG",
    # 接口文档默认不对外：本地需要时设 FINRAG_PUBLIC_DOCS=1 再启动。
    docs_url="/docs" if _PUBLIC_DOCS else None,
    redoc_url="/redoc" if _PUBLIC_DOCS else None,
    openapi_url="/openapi.json" if _PUBLIC_DOCS else None,
)
app.include_router(auth.router)

# 「停止」用：前端点停止时记一下，生成循环每圈看一眼，尽快收尾。
_STOPPED: set[str] = set()

# 请求幂等键。浏览器 EventSource 断线后会按固定间隔自动重连同一个 GET，
# /ask、/tutor 带副作用（落库 + 调模型），不去重就会把同一个问题写两遍、模型跑两遍。
_RID_ACTIVE: set[str] = set()
_RID_DONE: dict[str, float] = {}
_RID_TTL_SECONDS = 300.0


def _rid_expire() -> None:
    """丢掉超过保留期的幂等键，避免长期运行后字典无界增长。"""
    if len(_RID_DONE) < 512:
        return
    cutoff = time.time() - _RID_TTL_SECONDS
    for key in [k for k, done_at in _RID_DONE.items() if done_at < cutoff]:
        _RID_DONE.pop(key, None)


def _rid_is_duplicate(rid: str) -> bool:
    """同一个 rid 正在跑或刚跑完，都算重复请求。"""
    if not rid:
        return False
    if rid in _RID_ACTIVE:
        return True
    done_at = _RID_DONE.get(rid)
    return bool(done_at) and time.time() - done_at < _RID_TTL_SECONDS


def _rid_begin(rid: str) -> None:
    if rid:
        _RID_ACTIVE.add(rid)


def _rid_finish(rid: str) -> None:
    if not rid:
        return
    _RID_ACTIVE.discard(rid)
    _RID_DONE[rid] = time.time()
    _rid_expire()


def _client_ip(request: Request) -> str:
    """限流身份兜底：未登录时按 IP；登录后按 user:{id}。"""
    try:
        return (request.client.host if request.client else "") or "unknown"
    except Exception:  # noqa: BLE001
        return "unknown"


# N4：登录门禁。页面/版本/登录接口公开；其余数据与问答接口要 JWT。
_PUBLIC_PATHS = {"/", "/version", "/favicon.ico"}
_PUBLIC_PREFIXES = ("/auth/",)
_PROTECTED_PREFIXES = (
    "/ask",
    "/tutor",
    "/session",
    "/library",
    "/book",
    "/notes",
    "/upload",
    "/stats",
)


@app.middleware("http")
async def _auth_gate(request: Request, call_next):
    path = request.url.path
    if path in _PUBLIC_PATHS or path.startswith(_PUBLIC_PREFIXES):
        return await call_next(request)
    if path.startswith(_PROTECTED_PREFIXES):
        user = auth.user_from_request(request)
        if user is None:
            return JSONResponse(
                {"ok": False, "error": "未登录，请先登录。"},
                status_code=401,
                headers={"WWW-Authenticate": "Bearer"},
            )
        request.state.user = user
    return await call_next(request)


@app.on_event("startup")
def _log_observability() -> None:
    log_langsmith_status(logger)
    auth.log_status()
    auth.ensure_demo_user()

# 启动时读一次；每次请求再读盘，避免改 HTML 后还像旧页。
_HTML_PATH = _ROOT / "static" / "index.html"
_UPLOAD_DIR = _ROOT / "data" / "uploads"
_ALLOWED_UPLOAD = {".pdf", ".txt", ".md", ".markdown", ".epub", ".docx", ".pptx"}
_DEFERRED_UPLOAD = {".mobi", ".azw", ".azw3"}
# 单文件上限：整份文件会进内存一次，太大既撑爆容器也会把磁盘写满。
_MAX_UPLOAD_BYTES = 50 * 1024 * 1024
_SAFE_NAME = re.compile(r"[^\w.\u4e00-\u9fff\-]+", re.UNICODE)


def _load_home_html() -> str:
    return _HTML_PATH.read_text(encoding="utf-8")


@app.get("/")
def home():
    """读书页：每次从磁盘读 HTML，并禁止缓存。"""
    html = _load_home_html()
    return HTMLResponse(
        content=html,
        headers={
            "Cache-Control": "no-store, no-cache, must-revalidate, max-age=0",
            "Pragma": "no-cache",
            "Expires": "0",
        },
    )


@app.get("/version")
def version():
    """打开这个地址可确认是否连上新后端。"""
    text = _load_home_html()
    return JSONResponse(
        {
            "multi_turn": True,
            "has_session_tree": "book-node" in text,
            "project_root": str(_ROOT),
            "html_path": str(_HTML_PATH),
            "langsmith_tracing": langsmith_tracing_on(),
            "db": db_status(),
            "redis": cache.status(),
            "rate_limit": rate_limit.status(),
            "auth": auth.status(),
        }
    )


@app.get("/stats")
def stats_api():
    """本进程的 token 用量、首字延迟与成本估算（需登录，JSON）。

    `llm.ttft_ms`：模型收到请求到首个 token；`requests.first_token_ms`：请求开始到
    首个答案片段（含检索）。数据为进程内环形窗口，重启清空。
    """
    return JSONResponse(metrics.snapshot())


@app.post("/session/clear")
def session_clear(session_id: str = ""):
    """清空多轮会话（前端「新会话」）。"""
    clear(session_id)
    return JSONResponse({"ok": True})


@app.get("/sessions")
def sessions_list_api(doc_id: str = ""):
    """某本书下的会话列表（按最近活跃排序）。"""
    return JSONResponse({"ok": True, "sessions": list_sessions(doc_id)})


@app.post("/sessions/new")
def sessions_new_api(doc_id: str = ""):
    """新建一个空会话（挂在某本书下），点了立刻出现在侧栏。"""
    sid = create_session(doc_id)
    if not sid:
        return JSONResponse(
            {"ok": False, "error": "请提供 doc_id（书名）。"},
            status_code=400,
        )
    return JSONResponse({"ok": True, "session_id": sid})


@app.post("/sessions/stop")
def sessions_stop_api(session_id: str = ""):
    """前端点「停止」：给生成循环一个合作式取消信号。"""
    sid = (session_id or "").strip()
    if sid:
        _STOPPED.add(sid)
    return JSONResponse({"ok": True})


@app.get("/sessions/messages")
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
    for msg in messages:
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
            msg["hits"] = found
            msg["meta"] = {"hits_source": "citations"}
    return messages


@app.post("/sessions/rename")
def sessions_rename_api(payload: dict):
    ok = rename_session((payload or {}).get("session_id", ""), (payload or {}).get("title", ""))
    return JSONResponse({"ok": ok})


@app.post("/sessions/delete")
def sessions_delete_api(session_id: str = ""):
    return JSONResponse({"ok": delete_session(session_id)})


@app.get("/library")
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


@app.delete("/library")
def library_delete(doc_id: str = ""):
    """从书库删除一本书：磁盘文件 + 向量块 + BM25 刷新。"""
    return _library_delete_impl(doc_id)


@app.post("/library/delete")
def library_delete_post(doc_id: str = ""):
    """与 DELETE /library 相同；给前端稳妥走 POST，避免个别环境拦 DELETE。"""
    return _library_delete_impl(doc_id)


@app.get("/book/text")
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
    except FileNotFoundError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=404)
    except Exception as exc:
        logger.exception("读取全书失败")
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=500)


def _preview_source(doc_id: str) -> Path | None:
    """原件页来源：Office 用转好的 PDF，PDF 直接用原文件；其它格式没有。"""
    preview = preview_pdf(doc_id)
    if preview is not None:
        return preview
    src = resolve_book_path(doc_id)
    if src is not None and src.suffix.lower() == ".pdf":
        return src
    return None


@app.get("/book/pages")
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


@app.get("/book/page")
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


@app.get("/book/structure")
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


@app.get("/book/locate")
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
    except FileNotFoundError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=404)
    except KeyError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=404)
    except Exception as exc:
        logger.exception("定位切块失败")
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=500)


@app.get("/book")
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


@app.get("/book/toc")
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


@app.get("/book/section")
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


@app.get("/book/context")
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


def _safe_filename(name: str) -> str:
    base = Path(name or "book").name
    cleaned = _SAFE_NAME.sub("_", base).strip("._") or "book"
    return cleaned[:180]


@app.get("/upload/status")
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


@app.post("/upload")
async def upload_book(file: UploadFile = File(...)):
    """导入一本书到 data/uploads/，并增量写入向量库（不重嵌全书）。"""
    raw_name = file.filename or ""
    suffix = Path(raw_name).suffix.lower()
    if suffix in _DEFERRED_UPLOAD:
        return JSONResponse(
            {
                "ok": False,
                "error": "本版暂不支持 MOBI/AZW3。行程已排后续支持；请先用 PDF、TXT、MD 或 EPUB。",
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
    _UPLOAD_DIR.mkdir(parents=True, exist_ok=True)
    dest_name = _safe_filename(raw_name)
    if not dest_name.lower().endswith(suffix):
        dest_name = dest_name + suffix
    dest = _UPLOAD_DIR / dest_name
    tmp = dest.with_name(dest.name + ".part")
    try:
        # 多读 1 字节用于判断是否超限，避免把超大文件整个读进内存。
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
        # 先写 .part，再原子替换：写到一半失败不会留下半个文件。
        tmp.write_bytes(data)
        backup_existing(dest)
        tmp.replace(dest)

        # P1：先落盘 + 入队，立即返回 job_id；真正的切块/嵌入在 worker 里做。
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
                len(data),
                int(info.get("added_chunks") or info.get("chunks", 0)),
            )
        except Exception:  # noqa: BLE001
            logger.exception("登记 documents 失败（不影响上传成功）")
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


@app.get("/ask", response_class=EventSourceResponse)
def ask_api(
    request: Request,
    problem: str,
    session_id: str = "",
    doc_id: str = "",
    passage: str = "",
    rid: str = "",
):
    """先发 sources / phase，再发 think / token。session_id 非空则多轮。

    doc_id 非空则只检索该书（与侧栏书名 / chunk.doc_id 一致）；空=全库。
    passage 非空则带上阅读区框选原文（P2）。
    用户消息在开始时就落库：切走或刷新后仍能看到自己刚问的问题。
    """
    text = (problem or "").strip()
    sid = (session_id or "").strip()
    scope = (doc_id or "").strip() or None
    focus = (passage or "").strip() or None
    # P2-4：请求级计时。首字 = 用户看到第一个字（含检索耗时），模型侧 TTFT 在 gateway 里另记。
    _t0 = time.perf_counter()
    _first_ms: float | None = None
    _ok = False
    _error = False
    if not text:
        yield ServerSentEvent(raw_data="请先写一个问题。", event="token")
        yield ServerSentEvent(raw_data="ok", event="done")
        return
    if _rid_is_duplicate(rid):
        logger.info("忽略重复的问答请求：rid=%s session=%s", rid, sid)
        yield ServerSentEvent(raw_data="duplicate", event="done")
        return
    _rid_begin(rid)

    # 限流放在最前：被挡住就不落库、不检索、不调模型。事件走 SSE，前端能提示。
    user = getattr(request.state, "user", None)
    identity = f"user:{user['id']}" if user else "ip:" + _client_ip(request)
    allowed, limit_info = rate_limit.check(identity)
    if not allowed:
        logger.warning(
            "限流：%s 上限=%s/%ss 重试=%ss",
            identity,
            limit_info.get("limit"),
            limit_info.get("window"),
            limit_info.get("retry_after"),
        )
        yield ServerSentEvent(event="rate_limited", data=limit_info)
        yield ServerSentEvent(raw_data="rate_limited", event="done")
        return

    history = get(sid) if sid else []
    if sid:
        _STOPPED.discard(sid)  # 新一轮开始，清掉上一轮可能残留的停止信号
    saved = False
    user_saved = False
    error_text = "（本轮已中断）"
    answer_parts: list[str] = []
    hits: list[dict] = []
    # /ask 走 OpenAI SDK：用官方 trace 包一层根 run，LLM 由 wrap_openai 挂到其下
    ask_ctx = (
        ls_trace(
            name="ask",
            run_type="chain",
            inputs={
                "problem": text,
                "doc_id": scope or "",
                "has_passage": bool(focus),
            },
            tags=["ask"],
            metadata={"doc_id": scope or "", "session_id": sid},
        )
        if langsmith_tracing_on()
        else nullcontext()
    )
    try:
        if sid:
            append(sid, "user", text, scope or "")
            user_saved = True
        with ask_ctx:
            hits, stream, ask_meta = begin_ask(
                text, history=history, doc_id=scope, passage=focus
            )
            rq = (ask_meta.get("retrieve_query") or "").strip()
            rm = (ask_meta.get("rewrite_method") or "").strip()
            if rq:
                yield ServerSentEvent(
                    event="rewrite",
                    data={
                        "retrieve_query": rq,
                        "method": rm,
                    },
                )
            yield ServerSentEvent(
                event="sources",
                data=[
                    {
                        "id": hit.get("id"),
                        "doc_id": hit.get("doc_id"),
                        "page": hit.get("page"),
                        "text": hit.get("text") or "",
                    }
                    for hit in hits
                ],
            )
            near_miss = ask_meta.get("near_miss") or []
            if near_miss:
                yield ServerSentEvent(
                    event="near_miss",
                    data=[
                        {
                            "id": hit.get("id"),
                            "doc_id": hit.get("doc_id"),
                            "page": hit.get("page"),
                            "text": (hit.get("text") or "")[:400],
                        }
                        for hit in near_miss
                    ],
                )
            yield ServerSentEvent(event="phase", data={"phase": "thinking"})
            answer_started = False
            for hit_ok, think_piece, answer_piece in stream:
                if sid and sid in _STOPPED:
                    _STOPPED.discard(sid)
                    partial = "".join(answer_parts).strip()
                    stopped_text = (
                        partial + "\n\n（已停止）" if partial else "（已停止）"
                    )
                    if sid and session_exists(sid):
                        append(
                            sid,
                            "assistant",
                            stopped_text,
                            scope or "",
                            hits=hits,
                        )
                    saved = True
                    yield ServerSentEvent(raw_data="stopped", event="done")
                    return
                if not hit_ok:
                    if _first_ms is None:
                        _first_ms = (time.perf_counter() - _t0) * 1000
                    _ok = True
                    yield ServerSentEvent(raw_data=REFUSE_NO_HIT, event="token")
                    answer_parts.append(REFUSE_NO_HIT)
                    if sid:
                        append(
                            sid,
                            "assistant",
                            REFUSE_NO_HIT,
                            scope or "",
                            hits=hits,
                        )
                        saved = True
                    yield ServerSentEvent(raw_data="refused", event="done")
                    return
                if think_piece:
                    yield ServerSentEvent(event="think", data=think_piece)
                if answer_piece:
                    if _first_ms is None:
                        _first_ms = (time.perf_counter() - _t0) * 1000
                    if not answer_started:
                        yield ServerSentEvent(
                            event="phase", data={"phase": "answering"}
                        )
                        answer_started = True
                    yield ServerSentEvent(raw_data=answer_piece, event="token")
                    answer_parts.append(answer_piece)
            # 切片 5：流式收工后校验出处（/ask；Tutor 见 tutor_api）
            final_answer = "".join(answer_parts) or REFUSE_NO_HIT
            guarded, cite_report = apply_cite_guard(final_answer, hits)
            clean_answer = strip_cite_note(guarded)
            if clean_answer != final_answer:
                extra = clean_answer[len(final_answer) :]
                if extra:
                    yield ServerSentEvent(raw_data=extra, event="token")
            final_answer = clean_answer
            if not cite_report["ok"]:
                cite_problems = list(cite_report["unknown_cites"]) + list(
                    cite_report.get("page_mismatches") or []
                )
                yield ServerSentEvent(
                    event="cite_warning",
                    data={
                        "count": len(cite_problems),
                        "cites": cite_problems[:10],
                    },
                )
            if sid:
                append(
                    sid,
                    "assistant",
                    final_answer,
                    scope or "",
                    hits=hits,
                    meta={
                        "cite_ok": bool(cite_report["ok"]),
                        "unknown": len(cite_report["unknown_cites"]),
                    },
                )
                saved = True
            _ok = True
            yield ServerSentEvent(raw_data="ok", event="done")
    except Exception:
        logger.exception("网页问答失败")
        _error = True
        error_text = "（本轮出错，请重试）"
        yield ServerSentEvent(raw_data="出错了，详见服务端日志。", event="token")
        yield ServerSentEvent(raw_data="error", event="done")
    finally:
        metrics.record_request(
            endpoint="ask",
            first_token_ms=_first_ms,
            total_ms=(time.perf_counter() - _t0) * 1000,
            outcome="ok" if _ok else ("error" if _error else "aborted"),
        )
        # 前端切走/刷新会断开连接：给这一轮留一条可回看的收尾，别只剩半截。
        if sid and user_saved and not saved and session_exists(sid):
            try:
                partial = "".join(answer_parts).strip()
                interrupted = (
                    partial + "\n\n" + error_text if partial else error_text
                )
                append(
                    sid,
                    "assistant",
                    interrupted,
                    scope or "",
                    hits=hits,
                    meta={"interrupted": True},
                )
            except Exception:  # noqa: BLE001
                logger.exception("中断消息落库失败")
        _rid_finish(rid)


@app.get("/notes")
def notes_list_api(limit: int = 50):
    """P4：列出 data/notes 下的 Markdown 笔记。"""
    try:
        n = max(1, min(int(limit), 200))
    except ValueError:
        n = 50
    return JSONResponse({"ok": True, "notes": list_notes(limit=n)})


@app.post("/notes")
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


@app.get("/notes/{note_id}")
def notes_get_api(note_id: str):
    """P4：读取单条笔记全文。"""
    try:
        return JSONResponse({"ok": True, "note": get_note(note_id)})
    except KeyError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=404)


@app.get("/tutor", response_class=EventSourceResponse)
def tutor_api(
    request: Request,
    problem: str,
    session_id: str = "",
    doc_id: str = "",
    mode: str = "",
    rid: str = "",
):
    """P3–P5 Tutor：Agentic RAG + 笔记 + 可选费曼/小测。

    mode=feynman|quiz 时启用教学 system 后缀，并走 quiz_or_feynman 工具节点。
    事件：phase（thinking/answering）→ step → sources → token → done。
    框选 passage 仍走 /ask。
    """
    text = (problem or "").strip()
    sid = (session_id or "").strip()
    scope = (doc_id or "").strip() or None
    teach = (mode or "").strip() or None
    _t0 = time.perf_counter()
    _first_ms: float | None = None
    _ok = False
    if not text:
        yield ServerSentEvent(raw_data="请先写一个问题。", event="token")
        yield ServerSentEvent(raw_data="ok", event="done")
        return
    if _rid_is_duplicate(rid):
        logger.info("忽略重复的 Tutor 请求：rid=%s session=%s", rid, sid)
        yield ServerSentEvent(raw_data="duplicate", event="done")
        return
    _rid_begin(rid)

    # /ask 与 /tutor 共用一份配额：挡的是"刷接口"，不是只挡某一种问法。
    user = getattr(request.state, "user", None)
    identity = f"user:{user['id']}" if user else "ip:" + _client_ip(request)
    allowed, limit_info = rate_limit.check(identity)
    if not allowed:
        logger.warning(
            "限流(Tutor)：%s 上限=%s/%ss 重试=%ss",
            identity,
            limit_info.get("limit"),
            limit_info.get("window"),
            limit_info.get("retry_after"),
        )
        yield ServerSentEvent(event="rate_limited", data=limit_info)
        yield ServerSentEvent(raw_data="rate_limited", event="done")
        return

    history = get(sid) if sid else []
    if sid:
        _STOPPED.discard(sid)
    saved = False
    user_saved = False
    answer = ""
    hits: list[dict] = []
    notes: list[dict] = []
    try:
        if sid:
            append(sid, "user", text, scope or "")
            user_saved = True
        # 先给前端一个状态：Tutor 还在跑工具，不要白屏。
        yield ServerSentEvent(event="phase", data={"phase": "thinking"})
        answer_started = False
        for ev in stream_tutor(
            text, doc_id=scope, history=history, mode=teach
        ):
            if sid and sid in _STOPPED:
                _STOPPED.discard(sid)
                partial = (answer or "").strip()
                stopped_text = (
                    partial + "\n\n（已停止）" if partial else "（已停止）"
                )
                if session_exists(sid):
                    append(
                        sid,
                        "assistant",
                        stopped_text,
                        scope or "",
                        hits=hits,
                    )
                saved = True
                yield ServerSentEvent(raw_data="stopped", event="done")
                return
            kind = ev.get("type")
            if kind == "step":
                if _first_ms is None:
                    # Tutor 的"第一个字"是第一步工具状态，不是最终答案的首个 token
                    _first_ms = (time.perf_counter() - _t0) * 1000
                yield ServerSentEvent(
                    event="step",
                    data={
                        "type": ev.get("step_type"),
                        "name": ev.get("name"),
                        "args": ev.get("args") or {},
                        "preview": ev.get("preview") or "",
                        "label": ev.get("label") or "",
                    },
                )
            elif kind == "sources":
                hits = ev.get("hits") or []
                yield ServerSentEvent(event="sources", data=list(hits))
            elif kind == "token":
                if _first_ms is None:
                    _first_ms = (time.perf_counter() - _t0) * 1000
                if not answer_started:
                    answer_started = True
                    yield ServerSentEvent(
                        event="phase", data={"phase": "answering"}
                    )
                piece = ev.get("text") or ""
                answer += piece
                yield ServerSentEvent(raw_data=piece, event="token")
            elif kind == "replace":
                answer = ev.get("text") or ""
                if not answer_started:
                    answer_started = True
                    yield ServerSentEvent(
                        event="phase", data={"phase": "answering"}
                    )
                yield ServerSentEvent(raw_data=answer, event="replace")
            elif kind == "end":
                answer = ev.get("answer") or answer
                hits = ev.get("hits") or hits
                notes = ev.get("notes_saved") or notes
        # 与 /ask 同源：Tutor 本轮工具命中当作允许出处
        guarded, cite_report = apply_cite_guard(answer or "", hits)
        clean_answer = strip_cite_note(guarded)
        if clean_answer != answer:
            extra = clean_answer[len(answer) :]
            if extra:
                yield ServerSentEvent(raw_data=extra, event="token")
        answer = clean_answer
        if not cite_report.get("ok"):
            cite_problems = list(cite_report.get("unknown_cites") or []) + list(
                cite_report.get("page_mismatches") or []
            )
            logger.info("tutor cite_guard problems=%s", cite_problems)
            yield ServerSentEvent(
                event="cite_warning",
                data={
                    "count": len(cite_problems),
                    "cites": cite_problems[:10],
                },
            )
        if notes:
            yield ServerSentEvent(event="notes", data=notes)
        if sid:
            append(
                sid,
                "assistant",
                answer,
                scope or "",
                hits=hits,
                meta={
                    "cite_ok": bool(cite_report.get("ok")),
                    "unknown": len(cite_report.get("unknown_cites") or []),
                },
            )
            saved = True
        _ok = True
        yield ServerSentEvent(raw_data="ok", event="done")
    except Exception:
        logger.exception("Tutor 问答失败")
        _error = True
        yield ServerSentEvent(raw_data="Tutor 出错了，详见服务端日志。", event="token")
        yield ServerSentEvent(raw_data="error", event="done")
    finally:
        metrics.record_request(
            endpoint="tutor",
            first_token_ms=_first_ms,
            total_ms=(time.perf_counter() - _t0) * 1000,
            outcome="ok" if _ok else ("error" if _error else "aborted"),
        )
        if sid and user_saved and not saved and session_exists(sid):
            try:
                partial = (answer or "").strip()
                interrupted = (
                    partial + "\n\n（本轮已中断）"
                    if partial
                    else "（本轮已中断）"
                )
                append(
                    sid,
                    "assistant",
                    interrupted,
                    scope or "",
                    hits=hits,
                    meta={"interrupted": True},
                )
            except Exception:  # noqa: BLE001
                logger.exception("Tutor 中断消息落库失败")
        _rid_finish(rid)


if __name__ == "__main__":
    import os

    import uvicorn

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
    )
    # 本机默认只绑回环；Compose 里设 FINRAG_HOST=0.0.0.0 才能从宿主机访问。
    host = (os.getenv("FINRAG_HOST") or "127.0.0.1").strip() or "127.0.0.1"
    port = int((os.getenv("FINRAG_PORT") or "8001").strip() or "8001")
    print(f"读书助手启动 → http://{host}:{port}/")
    uvicorn.run(app, host=host, port=port)
