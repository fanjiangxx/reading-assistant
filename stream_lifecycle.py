from __future__ import annotations

import logging
import time
from contextlib import ExitStack, closing, nullcontext
from hashlib import sha256
from threading import Event, Lock

from fastapi import Request
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from fastapi.sse import ServerSentEvent
from langsmith import tracing_context
from starlette.types import Message, Receive, Scope, Send

import metrics
import rate_limit
from answer_contract import OUTPUT_LIMIT_NOTICE, OutputLimitError
from cite_check import check_cites
from evidence_delivery import Delivery
from model_transport import model_issue, request_model
from round_actions import ActionLog
from round_receipt import StopResult, saved_reply, with_receipt
from session_backend import SessionError, storage
from session_store import append, get
from session_store import session_exists as session_exists
from tutor_budget import note_notice

logger = logging.getLogger(__name__)


# 旧同步调用方仍可直接投递会话信号，HTTP 只操作已绑定的租约。
_STOPPED: set[str] = set()

# EventSource 断线会重连同一个 GET，按请求去重避免重复落库和调用模型。
_RID_ACTIVE: set[str] = set()
_RID_DONE: dict[str, float] = {}
_RID_TTL_SECONDS = 300.0
_RID_LOCK = Lock()
_LIVE: dict[str, set[RunLease]] = {}
_RID_RESULT: dict[str, StopResult] = {}


def _rid_expire() -> None:
    """丢掉超过保留期的幂等键，避免长期运行后字典无界增长。"""
    if len(_RID_DONE) < 512:
        return
    cutoff = time.time() - _RID_TTL_SECONDS
    for key in [k for k, done_at in _RID_DONE.items() if done_at < cutoff]:
        _RID_DONE.pop(key, None)
        _RID_RESULT.pop(key, None)


def _rid_is_duplicate(rid: str) -> bool:
    """同一个 rid 正在跑或刚跑完，都算重复请求。"""
    if not rid:
        return False
    if rid in _RID_ACTIVE:
        return True
    done_at = _RID_DONE.get(rid)
    return bool(done_at) and time.time() - done_at < _RID_TTL_SECONDS


def stop_session(session_id: str, rid: str) -> str:
    return stop_result(session_id, rid).status


def stop_result(session_id: str, rid: str) -> StopResult:
    sid = session_id.strip()
    with _RID_LOCK:
        live = _LIVE.get(sid, ())
        if rid:
            lease = next((run for run in live if run.rid == rid), None)
            if lease is None:
                previous = _RID_RESULT.get(rid)
                if previous and previous.sid == sid and rid in _RID_DONE and _rid_is_duplicate(rid):
                    return previous
                return StopResult(sid, "not_found")
        elif len(live) == 1:
            lease = next(iter(live))
        else:
            return StopResult(sid, "ambiguous" if live else "idle")
    lease.stop()
    return lease.result


def finished_digest(session_id: str, rid: str) -> str:
    with _RID_LOCK:
        result = _RID_RESULT.get(rid)
        if not result or result.sid != session_id.strip() or result.status != "finished":
            return ""
        if rid in _RID_ACTIVE or rid not in _RID_DONE or not _rid_is_duplicate(rid):
            return ""
        return result.digest


class StreamRoute(APIRoute):
    async def handle(self, scope: Scope, receive: Receive, send: Send) -> None:
        disconnected = Event()
        started = False
        scope.setdefault("state", {})["stream_disconnected"] = disconnected

        async def observe_receive() -> Message:
            message = await receive()
            if message["type"] == "http.disconnect":
                disconnected.set()
            return message

        async def observe_send(message: Message) -> None:
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
            try:
                await send(message)
            except OSError:
                disconnected.set()
                raise

        try:
            await super().handle(scope, observe_receive, observe_send)
        except SessionError as exc:
            if started:
                raise
            await JSONResponse(exc.payload(), status_code=exc.code)(scope, receive, send)


class RunLease:
    def __init__(self, endpoint: str, rid: str, session_id: str, doc_id: str, doc_ids: str):
        self._lock = Lock()
        self._closed = False
        self._status = None
        self.endpoint = endpoint
        self.rid = rid
        self.sid = (session_id or "").strip()
        self.owner_id = None
        self.scope = (doc_id or "").strip() or None
        scopes = [item.strip() for item in (doc_ids or "").split(",") if item.strip()]
        self.explicit_scope = self.scope in scopes
        if self.scope and self.scope not in scopes:
            scopes.insert(0, self.scope)
        self.scopes = scopes or None
        self.acquired = False
        self.admitted = False
        self._disconnected: Event | None = None
        self.first_ms = None
        self.started = time.perf_counter()
        self.outcome = "aborted"
        self.saved = False
        self.user_saved = False
        self.parent = None
        self.receipt = None
        self.actions = ActionLog()
        self.delivery = Delivery()
        self.issue = None
        self.answer = ""
        self.hits: list[dict] = []

    def __enter__(self):
        with _RID_LOCK:
            self.acquired = not _rid_is_duplicate(self.rid)
            if self.acquired and self.rid:
                _RID_ACTIVE.add(self.rid)
        return self

    def __exit__(self, exc_type, exc, traceback):
        if self.acquired:
            with self._lock:
                self._retire()

    def admit(self, request: Request) -> list[ServerSentEvent]:
        if not self.acquired:
            return [ServerSentEvent(raw_data="duplicate", event="done")]
        user = getattr(request.state, "user", None)
        self.owner_id = user["id"] if user else None
        identity = f"user:{user['id']}" if user else "ip:" + _client_ip(request)
        allowed, info = rate_limit.check(identity)
        if not allowed:
            logger.warning("限流：%s 重试=%ss", identity, info.get("retry_after"))
            return [
                ServerSentEvent(event="rate_limited", data=info),
                ServerSentEvent(raw_data="rate_limited", event="done"),
            ]
        self.admitted = True
        self._disconnected = getattr(request.state, "stream_disconnected", None)
        return []

    @property
    def disconnected(self) -> bool:
        return self._disconnected is not None and self._disconnected.is_set()

    def start(self, text, *, meta=None, from_review=False):
        if not self.sid:
            return []
        with self._lock:
            with _RID_LOCK:
                _LIVE.setdefault(self.sid, set()).add(self)
            history = []
            try:
                book = "" if from_review else self.scope or ""
                self.parent = append(
                    self.sid, "user", text, book, meta=meta,
                    owner_id=self.owner_id, history=history, explicit_scope=self.explicit_scope,
                )
                if self.parent is None:
                    if storage() != "memory":
                        raise SessionError("unconfirmed")
                    history = get(self.sid)
            except SessionError as exc:
                self._reject(exc)
                return []
            self.user_saved = True
            return history

    def mark_first(self):
        if self.first_ms is None:
            self.first_ms = (time.perf_counter() - self.started) * 1000

    def accept(self, piece: str, *, replace: bool = False):
        with self._lock:
            if self._closed or self.disconnected:
                return False
            self.answer = piece if replace else self.answer + piece
            return True

    def _reject(self, exc):
        self.issue = exc
        self._status = exc.status
        self.outcome = "error"
        self._retire()

    def _save(self, text, *, notice=None, **kwargs):
        if not self.sid:
            self.delivery.check_event("end")
        else:
            kwargs = self.actions.attach(self.parent, kwargs)
            try:
                text = self.delivery.persist(append, self, text, kwargs, notice)
            except SessionError as exc:
                self._reject(exc)
                return False
            self.saved = True
            self.receipt = saved_reply(self.parent, text, kwargs.get("meta"))
        return True

    def complete(self, **kwargs) -> bool:
        with self._lock:
            if self._closed or self.disconnected or self.saved:
                return False
            if not self._save(self.answer, **kwargs):
                return False
            self.outcome = "ok"
            return True

    def stopped(self):
        if self.sid in _STOPPED:
            with _RID_LOCK:
                legacy = self.sid in _STOPPED and _LIVE.get(self.sid) == {self}
                if legacy:
                    _STOPPED.discard(self.sid)
            if legacy:
                self.stop()
        return self._status == "stopped" or self.issue is not None

    def stop(self) -> str:
        with self._lock:
            if not self._closed and self.outcome == "aborted" and not self.disconnected:
                self.delivery.cancel()
                if self.user_saved and self._save(self.ending("（已停止）"), meta={"stopped": True}):
                    self._status = "stopped"
            self._retire()
            return self._status

    def fail(self, error) -> bool:
        with self._lock:
            if self._closed or self.disconnected or self.saved:
                return False
            self.outcome = "error"
            self._retire(error)
            return True

    def _retire(self, error=None):
        if self._closed:
            return
        self._closed = True
        self._status = self._status or ("finished" if self.outcome == "ok" else self.outcome)
        try:
            if self.admitted:
                self.finish(error)
        finally:
            digest = ""
            if self.rid and self.saved and self._status == "finished":
                digest = sha256(self.answer.strip().encode("utf-8")).hexdigest()
            self.result = StopResult(self.sid, self._status, digest, (self.receipt or {}).get("question_id", ""))
            with _RID_LOCK:
                if runs := _LIVE.get(self.sid):
                    runs.discard(self)
                    if not runs:
                        _LIVE.pop(self.sid)
                if self.rid:
                    _RID_ACTIVE.discard(self.rid)
                    if self.admitted:
                        _RID_DONE[self.rid] = time.time()
                        _RID_RESULT[self.rid] = self.result
                        _rid_expire()

    def ending(self, message):
        partial = self.answer.strip()
        return f"{partial}\n\n{message}" if partial else message

    def finish(self, error=None):
        metrics.record_request(
            endpoint=self.endpoint,
            first_token_ms=self.first_ms,
            total_ms=(time.perf_counter() - self.started) * 1000,
            outcome=self.outcome,
        )
        if self.user_saved and not self.saved and not self.issue:
            message = str(model_issue(error) or "（本轮出错，请重试）") if self.outcome == "error" else "（本轮已中断）"
            meta: dict[str, bool | str] = {"interrupted": True}
            if isinstance(error, OutputLimitError):
                meta["finish_reason"] = "length"
                message = OUTPUT_LIMIT_NOTICE
            if notice := note_notice(error):
                message = notice.message
                if notice.status and self.parent and self.parent.question_id:
                    meta["note_status"] = notice.status
            self._save(self.ending(message), meta=meta, notice=message)


def stream_scope(request: Request):
    # FastAPI 先退出 SSE 生产任务，再退出请求级依赖，此时可以安全关闭同步生成器。
    with ExitStack() as cleanup:
        request.state.stream_cleanup = cleanup
        yield


def run_stream(request, problem, lease, stream, extra):
    if not (text := (problem or "").strip()):
        yield ServerSentEvent(raw_data="请先写一个问题。", event="token")
        yield ServerSentEvent(raw_data="ok", event="done")
        return
    events = _leased_events(request, text, lease, stream, extra)
    if cleanup := getattr(request.state, "stream_cleanup", None):
        cleanup.callback(events.close)
    yield from lease.delivery.events(with_receipt(events, lease))


def _leased_events(request, text, lease, stream, extra):
    with lease:
        if denied := lease.admit(request):
            yield from denied
            return
        try:
            with request_model(lease.owner_id) as model, closing(stream(lease, text, extra, model)) as events:
                while not lease.disconnected and not lease.stopped():
                    with tracing_context(enabled=False) if model else nullcontext():
                        event = next(events, None)
                    if event is None or lease.stopped() or lease.disconnected:
                        break
                    lease.delivery.check_event(event.event)
                    yield event
        except Exception as exc:
            if lease.fail(exc):
                issue = model_issue(exc)
                logger.warning("%s 问答失败 category=%s", lease.endpoint, issue.reason if issue else "other")
                prefix = "\n\n" if lease.answer.strip() else ""
                if notice := note_notice(exc):
                    if notice.status:
                        yield ServerSentEvent(event="note_result", data={"status": notice.status})
                    yield ServerSentEvent(raw_data=prefix + notice.message, event="token")
                elif not lease.issue:
                    text = OUTPUT_LIMIT_NOTICE if isinstance(exc, OutputLimitError) else str(issue or "本轮问答出错，请重试。")
                    yield ServerSentEvent(raw_data=prefix + text, event="token")
        if lease.disconnected:
            return
        if lease.issue:
            data = dict(lease.issue.payload(), session_id=lease.sid, rid=lease.rid)
            if lease.parent and lease.parent.question_id:
                data["question_id"] = lease.parent.question_id
            yield ServerSentEvent(event="session_error", data=data)
        if lease.issue or lease.outcome == "error":
            yield ServerSentEvent(raw_data="error", event="done")
        elif lease.stopped():
            yield ServerSentEvent(raw_data="stopped", event="done")


def finish_answer(lease):
    report = check_cites(lease.answer, lease.hits)
    if not report["ok"]:
        cites = report["unknown_cites"] + report["page_mismatches"]
        yield ServerSentEvent(event="cite_warning", data={"count": len(cites), "cites": cites[:10]})
    return {"cite_ok": report["ok"], "unknown": len(report["unknown_cites"])}


def _client_ip(request: Request) -> str:
    """限流身份兜底：未登录时按 IP；登录后按 user:{id}。"""
    try:
        return (request.client.host if request.client else "") or "unknown"
    except Exception:  # noqa: BLE001
        return "unknown"
