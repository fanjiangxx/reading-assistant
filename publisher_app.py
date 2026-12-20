"""Private publisher process. This app is never mounted on the public API."""

import hashlib
import hmac
import re
import ssl
from contextlib import asynccontextmanager, contextmanager
from contextvars import ContextVar
from threading import Condition, Event, Thread

from fastapi import FastAPI, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse, Response

import reindex
import worker
from db import legacy_owner
from doc_catalog import Conflict
from job_state import Pending
from publication_access import MAX_UPLOAD_BYTES, Membership, bind_shared_publications
from publication_port import Command, public_result
from published_book import LegacyLibrary


def _peer(scope, fingerprint):
    tls = scope.get("extensions", {}).get("tls") or {}
    chain = tls.get("client_cert_chain")
    if scope.get("scheme") != "https" or tls.get("client_cert_error") or not chain:
        return False
    try:
        der = ssl.PEM_cert_to_DER_cert(chain[0])
    except (TypeError, ValueError, AttributeError):
        return False
    return hmac.compare_digest(hashlib.sha256(der).hexdigest(), fingerprint)


async def read_command(fields, query, encoded, stream):
    if len(fields) != 1 or query or encoded:
        raise ValueError
    cmd = Command.model_validate_json(fields[0])
    cmd.check()
    limit = MAX_UPLOAD_BYTES if cmd.action == "put" else 0
    search = cmd.reading and cmd.reading.part == "matches"
    if cmd.reading and cmd.reading.question:
        raise ValueError
    if search:
        limit = 65536
    data = bytearray()
    async for chunk in stream:
        if len(data) + len(chunk) > limit:
            raise ValueError
        data.extend(chunk)
    if limit and not data:
        raise ValueError
    if search:
        reading = cmd.reading.model_copy(update={"question": data.decode("utf-8")})
        cmd = cmd.model_copy(update={"reading": reading})
    return cmd, bytes(data)


def _invoke(port, cmd, body):
    if cmd.action == "put":
        return port.upload(cmd.uid, cmd.job_id, cmd.name, body, expected=cmd.expected)
    if cmd.action == "delete":
        return port.remove(cmd.uid, cmd.job_id, cmd.name, expected=cmd.expected)
    if cmd.action == "books":
        return port.books(cmd.uid, reading=cmd.reading) if cmd.reading else port.books(cmd.uid, versions=cmd.versions)
    return port.status(cmd.uid, cmd.job_id, details=cmd.details)


def _namespace(uid):
    # Uploaded filenames cannot start with "_". Dedicated libraries retain original keys.
    return "" if uid == legacy_owner() else f"_r{uid}_"


def _private_command(cmd, prefix):
    if cmd.reading:
        reading = cmd.reading
        fields = {"doc_id": prefix + reading.doc_id}
        if reading.chunk_id:
            fields["chunk_id"] = prefix + reading.chunk_id
        return cmd.model_copy(update={"reading": reading.model_copy(update=fields)})
    if cmd.name is not None:
        return cmd.model_copy(update={"name": prefix + cmd.name})
    return cmd


def _public_names(value, prefix):
    """Translate identifiers only. Never edit book text, titles or evidence."""
    if not prefix:
        return value
    if isinstance(value, list):
        return [_public_names(row, prefix) for row in value]
    if not isinstance(value, dict):
        return value
    result = {}
    for key, item in value.items():
        if key in {"name", "path_rel", "filename", "doc_id", "absent", "chunk_id", "id"} and isinstance(item, str):
            result[key] = item.removeprefix(prefix)
        else:
            result[key] = _public_names(item, prefix)
    return result


def _dispatcher(service, eligible):
    active = ContextVar("operation")

    def verify(uid, action):
        cmd = active.get()
        if cmd.uid == uid and cmd.action == action and eligible(uid, action) is True:
            try:
                cmd.check()
            except PermissionError:
                raise Pending from None
            return Membership(uid, action, cmd.expires_at, _namespace(uid))
        return None

    port = bind_shared_publications(service, verify=verify)

    def dispatch(cmd, data):
        cmd.check()
        token = active.set(cmd)
        try:
            prefix = _namespace(cmd.uid)
            result = _invoke(port, _private_command(cmd, prefix), data)
            if verify(cmd.uid, cmd.action) is None:
                raise PermissionError
            return public_result(cmd, _public_names(result, prefix))
        finally:
            active.reset(token)

    return dispatch


class _Session:
    def __init__(self):
        self.started = Event()
        self.stopped = Event()
        self.shutdown = Event()
        self.condition = Condition()
        self.running = 0
        self.failure = None

    def ready(self):
        return self.started.is_set() and not self.stopped.is_set() and not self.shutdown.is_set()

    def dispatch(self, cmd, data):
        with self.condition:
            if not self.ready():
                raise Pending
            self.running += 1
        try:
            return self._dispatch(cmd, data)
        finally:
            with self.condition:
                self.running -= 1
                self.condition.notify_all()

    def run(self, resources, eligible):
        try:
            with resources() as options:
                if options.get("workspace") is None or not callable(options.get("cold_reader")):
                    raise ValueError("缺少独立工作区或只读校验")
                root, draft = options["root"], options["workspace"]
                if (not root.is_absolute() or not draft.is_absolute() or root.is_relative_to(draft)
                        or draft.is_relative_to(root)):
                    raise ValueError("发布工作区必须独立")
                service = reindex.open_publications(**options)
                self._dispatch = _dispatcher(service, eligible)
                self.started.set()
                try:
                    worker.run_catalog(service, self.shutdown)
                finally:
                    self.stopped.set()
                    with self.condition:
                        self.condition.wait_for(lambda: self.running == 0)
        except Exception as exc:
            self.failure = exc
        finally:
            self.stopped.set()
            self.started.set()


@contextmanager
def publisher_session(resources, eligible):
    if not callable(resources) or not callable(eligible):
        raise ValueError("发布端未装配")
    session = _Session()
    scanner = Thread(target=session.run, args=(resources, eligible), daemon=True)
    scanner.start()
    try:
        if not session.started.wait(10):
            raise TimeoutError("发布端未就绪")
        if session.failure:
            raise ValueError("发布工作区或服务不可用") from None
        yield session
    finally:
        session.shutdown.set()
        scanner.join(7)
        if scanner.is_alive():
            raise TimeoutError("发布端仍在退出")
    if session.failure:
        raise RuntimeError("发布端服务中断")


async def handle(dispatch, fields, query, encoded, stream):
    try:
        cmd, body = await read_command(fields, query, encoded, stream)
        return 200, await run_in_threadpool(dispatch, cmd, body)
    except PermissionError:
        return 403, None
    except LegacyLibrary:
        return 412, None
    except Conflict:
        return 409, None
    except ValueError:
        return 400, None
    except Exception:
        return 503, None


def response_headers(status):
    if status == 412:
        return {"X-Publication-Result": "legacy"}
    if status == 403:
        return {"X-Publication-Result": "denied"}
    return {"Cache-Control": "no-store"}


def create_publisher(*, resources, eligible, peer_fingerprint):
    if not callable(eligible) or not re.fullmatch("[0-9a-f]{64}", peer_fingerprint):
        raise ValueError("发布端配置无效")

    @asynccontextmanager
    async def lifespan(app):
        with publisher_session(resources, eligible) as session:
            yield {"dispatch": session.dispatch}

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)

    @app.post("/publication")
    async def publication(request: Request):
        if not _peer(request.scope, peer_fingerprint):
            return Response(status_code=403)
        status, result = await handle(request.state.dispatch, request.headers.getlist("X-Publication"),
                                      request.url.query, "Content-Encoding" in request.headers, request.stream())
        return JSONResponse(result, status_code=status, headers=response_headers(status))

    return app
