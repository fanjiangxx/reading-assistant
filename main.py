"""FastAPI entry point for the reading assistant."""

from __future__ import annotations

import logging
import os
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import Depends, FastAPI
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from project_env import startup_environment

with startup_environment(__name__, override=True):
    import auth
    import cache
    import rate_limit
    from active_corpus import request_corpus
    from db import status as db_status
    from observability import langsmith_tracing_on, log_langsmith_status
    from publication_port import open_port
    from publication_runtime import configured_endpoint
    from routers import (
        chat,
        credentials,
        library,
        model_settings,
        notes,
        practice,
        reader,
        sessions,
    )
    from routers.security import (
        AuthenticationRequired,
        PrivateResponses,
        unauthenticated_response,
    )

_ROOT = Path(__file__).resolve().parent
_STATIC_DIR = _ROOT / "static"
_HTML_PATH = _STATIC_DIR / "index.html"
logger = logging.getLogger(__name__)
_PUBLIC_DOCS = (os.getenv("FINRAG_PUBLIC_DOCS") or "").strip().lower() in {"1", "true", "yes"}


@asynccontextmanager
async def lifespan(app: FastAPI):
    endpoint = configured_endpoint("api")
    if endpoint is None:
        endpoint = getattr(app.state, "publication_endpoint", None)
    log_langsmith_status(logger)
    auth.log_status()
    auth.ensure_demo_user()
    with open_port(endpoint) as bind:
        yield {"bind_publications": bind}


app = FastAPI(
    title="FinRAG",
    docs_url="/docs" if _PUBLIC_DOCS else None,
    redoc_url="/redoc" if _PUBLIC_DOCS else None,
    openapi_url="/openapi.json" if _PUBLIC_DOCS else None,
    lifespan=lifespan,
)
app.add_middleware(PrivateResponses)
app.add_exception_handler(AuthenticationRequired, unauthenticated_response)
for router in (
    auth.router, library.router, sessions.router, reader.router, chat.router, notes.router,
    model_settings.router, practice.router, credentials.router,
):
    deps = [Depends(request_corpus, scope="request")] if router in (chat.router, sessions.router) else []
    app.include_router(router, dependencies=deps)


ANSWER_ASSETS = frozenset({
    "answer-NM6U7OPI.js", "evidence-model.js", "manifest.json",
    "NOTICES.txt", "part-AYHZPDM5.js", "part-MBUL5SJA.js",
})


class RevalidatingStaticFiles(StaticFiles):
    async def get_response(self, path, scope):
        parts = Path(path).parts
        if parts and parts[0].rstrip(" .").casefold() == "answer":
            if (len(parts) != 2 or parts[1] not in ANSWER_ASSETS
                    or not scope["path"].endswith("/static/answer/" + parts[1])):
                return JSONResponse({"detail": "Not Found"}, status_code=404)
        response = await super().get_response(path, scope)
        response.headers["Cache-Control"] = "no-cache"
        return response


app.mount("/static", RevalidatingStaticFiles(directory=_STATIC_DIR), name="static")


@app.get("/health")
def health():
    return {"ok": True}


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


def _store_status(snapshot: dict, backend: str) -> dict:
    state = snapshot.get("state")
    if state not in ("disabled", "unprobed", "ready", "degraded", "unavailable", "failed"):
        state = "unprobed"
    mode = snapshot.get("mode")
    actual = snapshot.get("backend")
    allowed = ("memory", "redis") if backend == "rate" else (backend,)
    if state in ("ready", "degraded") and actual not in allowed:
        state = "unprobed"
    reason = "unavailable" if state in ("unavailable", "degraded") else "failed" if state == "failed" else ""
    out = {
        "backend": actual if actual in (*allowed, "fallback") else "unknown",
        "mode": mode if mode in ("auto", "off", "mysql") else "unknown",
        "state": state,
        "reason": reason,
    }
    if backend == "redis":
        out["url"] = ""
    if backend == "rate":
        out["enabled"] = snapshot.get("enabled") is True and state in ("ready", "degraded")
        for key in ("limit", "window"):
            if type(snapshot.get(key)) is int:
                out[key] = snapshot[key]
    return out


@app.get("/version")
def version():
    """打开这个地址可确认是否连上新后端。"""
    return JSONResponse(
        {
            "multi_turn": True,
            "has_session_tree": True,
            "langsmith_tracing": langsmith_tracing_on(),
            "db": _store_status(db_status(), "mysql"),
            "redis": _store_status(cache.status(), "redis"),
            "rate_limit": _store_status(rate_limit.status(), "rate"),
            "auth": {key: value for key, value in auth.status().items() if key in {"enabled", "token_minutes", "cookie_secure"}},
        }
    )


if __name__ == "__main__":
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
