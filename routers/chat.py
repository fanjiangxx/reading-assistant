from __future__ import annotations

from contextlib import ExitStack, closing, nullcontext
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse
from fastapi.sse import ServerSentEvent
from langsmith import trace as ls_trace

import metrics
from answer_contract import REFUSAL_SENTENCE
from answer_evidence import ask_windows, build_evidence
from notes_store import web_note_owner
from observability import langsmith_tracing_on
from pipeline import begin_ask
from round_receipt import start_turn
from routers.evidence import Review, _conflict, resolve_review, review_stream
from routers.security import AUTHENTICATED
from session_backend import SessionError
from session_store import owned_session
from sse_response import EVENT_RESPONSES, ChatEventResponse
from stream_lifecycle import _STOPPED as _STOPPED
from stream_lifecycle import (
    RunLease,
    StreamRoute,
    finish_answer,
    run_stream,
    stop_result,
    stream_scope,
)
from thinking_mode import current as thinking_mode
from tutor_agent import stream_tutor

router = APIRouter(dependencies=AUTHENTICATED)
_streams = APIRouter(
    route_class=StreamRoute, dependencies=[Depends(stream_scope, scope="request")], responses=EVENT_RESPONSES
)


def _validate_passage(request: Request):
    params = request.query_params
    quote = params.get("passage", "").strip()
    if not quote:
        return

    from active_corpus import binding
    from doc_catalog import Conflict
    from job_state import Pending
    from publication_intent import target_version
    from published_book import Selection, checked
    from routers.library import _catalog

    stale = _conflict("所选原文已失效，请重新选取或移除后再发送。")
    try:
        version = target_version(request)
        name = params.get("doc_id", "").strip()
        if not version or len(params.getlist("doc_id")) != 1 or len(params.getlist("passage")) != 1:
            raise stale
        text = Selection(doc_id=name, part="text", version=version)
    except ValueError as exc:
        raise stale from exc

    try:
        corpus = binding()
        if corpus is None or corpus.request is not request:
            raise Pending
        port, uid = _catalog(request)
        page = checked(text, port.books(uid, reading=text))
        if "absent" in page or quote not in page["data"]["text"]:
            raise stale
        body = page["data"]["text"]
        offsets = params.getlist("passage_start")
        if len(quote) > 800 or len(offsets) > 1:
            raise stale
        start = body.find(quote)
        if offsets:
            raw = offsets[0]
            if not raw.isascii() or not raw.isdecimal() or len(raw) > 10:
                raise stale
            start = int(raw)
            if not body.startswith(quote, start):
                raise stale
        elif body.find(quote, start + 1) >= 0:
            start = None
        request.state.passage_snapshot = dict(doc=name, version=version, quote=quote, start=start)
        stamp = Selection(doc_id=name, part="stamp", version=version)
        if "absent" in checked(stamp, port.books(uid, reading=stamp)):
            raise stale
        corpus.rows()
        if corpus.names.get(name) != version:
            raise stale
    except Conflict as exc:
        raise stale from exc
    except PermissionError as exc:
        raise HTTPException(403, "当前账号无权操作这份资料。") from exc
    except (Pending, TypeError, ValueError) as exc:
        raise HTTPException(503, "暂时无法读取这份资料，请稍后重试。") from exc


@_streams.get("/ask", response_class=ChatEventResponse, dependencies=[Depends(_validate_passage)])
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
    lease.passage_snapshot = getattr(request.state, "passage_snapshot", None)
    yield from run_stream(request, problem, lease, _ask_stream, passage)


@_streams.post("/ask/evidence", response_class=ChatEventResponse)
def review_api(request: Request, review: Annotated[Review, Depends(resolve_review)]):
    body = review.body
    lease = RunLease("ask", body.rid, body.sid, review.doc_id, "")
    lease.scopes = list(dict.fromkeys(w["doc_id"] for w in review.windows))
    yield from run_stream(request, body.question, lease, _review, review)


def _review(lease, text, review, model):
    if (yield from start_turn(lease, text, meta=review.parent, from_review=True)) is None:
        return
    lease.hits = review.hits()
    lease.actions.record("review", "selected")
    with closing(review_stream(review, lease.hits, model)) as stream:
        yield from _ask_sources(lease.hits, {})
        if (yield from _answer_tokens(lease, stream)):
            yield from _complete(lease, review.windows, parent=review.parent)


def _ask_stream(lease, text, passage, model):
    focus = (passage or "").strip() or None
    snapshot = getattr(lease, "passage_snapshot", None)
    history = yield from start_turn(lease, text, meta={"passage_v1": snapshot} if snapshot else None)
    if history is None:
        return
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
        lease.actions.retrieval(meta)
        if close := getattr(stream, "close", None):
            cleanup.callback(close)
        yield from _ask_sources(lease.hits, meta)
        if (yield from _answer_tokens(lease, stream)):
            yield from _complete(lease, ask_windows(lease.hits, meta))


def _answer_tokens(lease, stream):
    yield ServerSentEvent(event="phase", data={"phase": "thinking"})
    answer_started = False
    thinking = False
    for hit_ok, think_piece, answer_piece in stream:
        if lease.disconnected or lease.stopped():
            return False
        if not hit_ok:
            lease.mark_first()
            lease.accept(REFUSAL_SENTENCE, replace=True)
            if lease.complete():
                yield ServerSentEvent(raw_data=lease.answer, event="token")
                yield ServerSentEvent(raw_data="refused", event="done")
            return False
        if think_piece and thinking_mode().public:
            yield ServerSentEvent(event="reasoning_delta", data=think_piece)
        elif think_piece and not thinking and (not thinking_mode().provider or thinking_mode().enabled):
            thinking = True
            yield ServerSentEvent(event="think", data="正在整理回答…")
        if answer_piece:
            lease.mark_first()
            if not answer_started:
                yield ServerSentEvent(event="phase", data={"phase": "answering"})
                answer_started = True
            if not lease.accept(answer_piece):
                return False
            yield ServerSentEvent(raw_data=answer_piece, event="token")
    if not lease.answer.strip():
        raise RuntimeError("模型未返回正文")
    return True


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


@_streams.get("/tutor", response_class=ChatEventResponse)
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
    history = yield from start_turn(lease, text)
    if history is None:
        return
    notes = []
    windows = []
    yield ServerSentEvent(event="phase", data={"phase": "thinking"})
    answer_started = False
    for ev in stream_tutor(
        text, doc_id=lease.scope, history=history, mode=(mode or "").strip() or None,
        doc_ids=lease.scopes, connection=model, owner_id=web_note_owner(lease.owner_id),
    ):
        if lease.disconnected or lease.stopped():
            return
        kind = ev.get("type")
        if kind == "reasoning_delta" and thinking_mode(tutor=True).public:
            yield ServerSentEvent(event="reasoning_delta", data=ev["text"])
        elif kind == "step":
            lease.mark_first()
            yield ServerSentEvent(event="step", data=lease.actions.tutor_step(ev))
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
            windows = ev.get("windows") or []
    yield from _complete(lease, windows, notes=notes)


def _complete(lease, windows, *, notes=None, parent=None):
    cite_meta = yield from finish_answer(lease)
    if notes:
        yield ServerSentEvent(event="notes", data=notes)
    graph = None
    if owned_session(lease.sid, lease.owner_id):
        graph = build_evidence(lease, windows, parent=parent)
        if graph:
            cite_meta["evidence_v1"] = graph
    if lease.complete(meta=cite_meta):
        if graph:
            yield ServerSentEvent(event="evidence", data=graph)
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
    result = stop_result(session_id, rid)
    status = result.status
    if status in {"unavailable", "failed", "unconfirmed", "missing", "invalid"}:
        issue = SessionError(status)
        return JSONResponse(issue.payload(), status_code=issue.code)
    response = JSONResponse({"ok": status in {"stopped", "finished", "idle"}, "status": status})
    if result.question_id:
        response.headers["X-Question-Id"] = result.question_id
    if result.digest and rid:
        response.headers["X-Answer-SHA256"] = result.digest
    return response
