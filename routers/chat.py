from __future__ import annotations

from contextlib import ExitStack, nullcontext

from fastapi import APIRouter, Depends, Request
from fastapi.responses import EventSourceResponse, JSONResponse
from fastapi.sse import ServerSentEvent
from langsmith import trace as ls_trace

import metrics
from answer_contract import REFUSAL_SENTENCE
from observability import langsmith_tracing_on
from pipeline import begin_ask
from routers.security import AUTHENTICATED
from stream_lifecycle import _STOPPED as _STOPPED
from stream_lifecycle import (
    RunLease,
    StreamRoute,
    finish_answer,
    finished_digest,
    run_stream,
    stop_session,
    stream_scope,
)
from tutor_agent import stream_tutor

router = APIRouter(dependencies=AUTHENTICATED)
_streams = APIRouter(route_class=StreamRoute, dependencies=[Depends(stream_scope, scope="request")])


@_streams.get("/ask", response_class=EventSourceResponse)
def ask_api(
    request: Request,
    problem: str,
    session_id: str = "",
    doc_id: str = "",
    passage: str = "",
    rid: str = "",
    doc_ids: str = "",
):
    lease = RunLease("ask", rid, session_id, doc_id, doc_ids)
    yield from run_stream(request, problem, lease, _ask_stream, passage)


def _ask_stream(lease, text, passage, model):
    focus = (passage or "").strip() or None
    history = lease.start(text)
    scope = lease.scope
    ask_ctx = (
        ls_trace(
            name="ask",
            run_type="chain",
            inputs={"problem": text, "doc_id": scope or "", "has_passage": bool(focus)},
            tags=["ask"],
            metadata={"doc_id": scope or "", "session_id": lease.sid},
        )
        if not model and langsmith_tracing_on()
        else nullcontext()
    )
    with ask_ctx, ExitStack() as cleanup:
        lease.hits, stream, meta = begin_ask(
            text, history=history, doc_id=scope, passage=focus, doc_ids=lease.scopes, connection=model
        )
        if close := getattr(stream, "close", None):
            cleanup.callback(close)
        yield from _ask_sources(lease.hits, meta)
        yield ServerSentEvent(event="phase", data={"phase": "thinking"})
        answer_started = False
        for hit_ok, think_piece, answer_piece in stream:
            if lease.disconnected or lease.stopped():
                return
            if not hit_ok:
                lease.mark_first()
                lease.accept(REFUSAL_SENTENCE, replace=True)
                if lease.complete():
                    yield ServerSentEvent(raw_data=lease.answer, event="token")
                    yield ServerSentEvent(raw_data="refused", event="done")
                return
            if think_piece:
                yield ServerSentEvent(event="think", data=think_piece)
            if answer_piece:
                lease.mark_first()
                if not answer_started:
                    yield ServerSentEvent(event="phase", data={"phase": "answering"})
                    answer_started = True
                if not lease.accept(answer_piece):
                    return
                yield ServerSentEvent(raw_data=answer_piece, event="token")
        if not lease.answer.strip():
            raise RuntimeError("模型未返回正文")
        cite_meta = yield from finish_answer(lease)
        if lease.complete(meta=cite_meta):
            yield ServerSentEvent(raw_data="ok", event="done")


def _ask_sources(hits, meta):
    query = (meta.get("retrieve_query") or "").strip()
    if query:
        yield ServerSentEvent(
            event="rewrite",
            data={"retrieve_query": query, "method": (meta.get("rewrite_method") or "").strip()},
        )
    for event, group in (("sources", hits), ("near_miss", meta.get("near_miss") or [])):
        if group or event == "sources":
            yield ServerSentEvent(
                event=event,
                data=[
                    {
                        "id": hit.get("id"),
                        "doc_id": hit.get("doc_id"),
                        "page": hit.get("page"),
                        "text": (hit.get("text") or "")[:400 if event == "near_miss" else None],
                    }
                    for hit in group
                ],
            )


@_streams.get("/tutor", response_class=EventSourceResponse)
def tutor_api(
    request: Request,
    problem: str,
    session_id: str = "",
    doc_id: str = "",
    mode: str = "",
    rid: str = "",
    doc_ids: str = "",
):
    lease = RunLease("tutor", rid, session_id, doc_id, doc_ids)
    yield from run_stream(request, problem, lease, _tutor_stream, mode)


def _tutor_stream(lease, text, mode, model):
    history = lease.start(text)
    notes = []
    yield ServerSentEvent(event="phase", data={"phase": "thinking"})
    answer_started = False
    for ev in stream_tutor(
        text, doc_id=lease.scope, history=history, mode=(mode or "").strip() or None,
        doc_ids=lease.scopes, connection=model,
    ):
        if lease.disconnected or lease.stopped():
            return
        kind = ev.get("type")
        if kind == "step":
            lease.mark_first()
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
            lease.hits = ev.get("hits") or []
            yield ServerSentEvent(event="sources", data=list(lease.hits))
        elif kind in {"token", "replace"}:
            if kind == "token":
                lease.mark_first()
            if not answer_started:
                answer_started = True
                yield ServerSentEvent(event="phase", data={"phase": "answering"})
            piece = ev.get("text") or ""
            if not lease.accept(piece, replace=kind == "replace"):
                return
            yield ServerSentEvent(raw_data=piece, event=kind)
        elif kind == "end":
            if ev.get("answer"):
                lease.accept(ev["answer"], replace=True)
            lease.hits = ev.get("hits") or lease.hits
            notes = ev.get("notes_saved") or notes
    cite_meta = yield from finish_answer(lease)
    if notes:
        yield ServerSentEvent(event="notes", data=notes)
    if lease.complete(meta=cite_meta):
        yield ServerSentEvent(raw_data="ok", event="done")


router.include_router(_streams)


@router.get("/stats")
def stats_api():
    """本进程的 token 用量、首字延迟与成本估算（需登录，JSON）。

    `llm.ttft_ms`：模型收到请求到首个 token；`requests.first_token_ms`：请求开始到
    首个答案片段（含检索）。数据为进程内环形窗口，重启清空。
    """
    return JSONResponse(metrics.snapshot())


@router.post("/stop")
@router.post("/sessions/stop")
def sessions_stop_api(session_id: str = "", rid: str = ""):
    """指定请求只停止该轮。旧客户端省略 rid 时仅匹配唯一活动轮。"""
    status = stop_session(session_id, rid)
    response = JSONResponse({"ok": status in {"stopped", "finished", "idle"}, "status": status})
    if status == "finished" and rid:
        if digest := finished_digest(session_id, rid):
            response.headers["X-Answer-SHA256"] = digest
    return response
