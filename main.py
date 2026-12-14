"""FastAPI entry point for the reading assistant."""

from __future__ import annotations

import logging
import os
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from project_env import startup_environment

with startup_environment(__name__, override=True):
    import auth
    import cache
    import rate_limit
    from db import status as db_status
    from observability import langsmith_tracing_on, log_langsmith_status
    from routers import chat, library, model_settings, notes, practice, reader, sessions
    from routers.security import AuthenticationRequired, unauthenticated_response

_ROOT = Path(__file__).resolve().parent
_STATIC_DIR = _ROOT / "static"
_HTML_PATH = _STATIC_DIR / "index.html"
logger = logging.getLogger(__name__)
_PUBLIC_DOCS = (os.getenv("FINRAG_PUBLIC_DOCS") or "").strip().lower() in {"1", "true", "yes"}



@asynccontextmanager
async def lifespan(app: FastAPI):
    log_langsmith_status(logger)
    auth.log_status()
    auth.ensure_demo_user()
    yield


app = FastAPI(
    title="FinRAG",
    docs_url="/docs" if _PUBLIC_DOCS else None,
    redoc_url="/redoc" if _PUBLIC_DOCS else None,
    openapi_url="/openapi.json" if _PUBLIC_DOCS else None,
    lifespan=lifespan,
)
app.add_exception_handler(AuthenticationRequired, unauthenticated_response)
for router in (
    auth.router, library.router, sessions.router, reader.router, chat.router, notes.router,
    model_settings.router, practice.router,
):
    app.include_router(router)


class RevalidatingStaticFiles(StaticFiles):
    async def get_response(self, path, scope):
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


@app.get("/version")
def version():
    """打开这个地址可确认是否连上新后端。"""
    return JSONResponse(
        {
            "multi_turn": True,
            "has_session_tree": True,
            "langsmith_tracing": langsmith_tracing_on(),
            "db": db_status(),
            "redis": cache.status(),
            "rate_limit": rate_limit.status(),
            "auth": {key: value for key, value in auth.status().items() if key not in {"demo_user", "secret_is_default"}},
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
