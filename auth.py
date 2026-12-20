"""N4：JWT 最小登录。

口径（2026-12 官方 FastAPI 教程）：
- JWT 用 PyJWT（HS256）；
- 密码哈希用 pwdlib[argon2]（passlib 在 Python 3.13 已不可用）。
- 浏览器用 HttpOnly Cookie 带 token，EventSource 同源自动带上；
  API 客户端也可以走 `Authorization: Bearer`。

专用站点固定原读者编号，登录名和密码可更新。通用开发环境保留原登录方式。
"""

from __future__ import annotations

import logging
import os
from datetime import UTC, datetime, timedelta
from typing import Annotated
from urllib.parse import quote

import jwt
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pwdlib import PasswordHash

from db import cursor, personal_site

logger = logging.getLogger(__name__)

COOKIE_NAME = "finrag_token"
ACCOUNT_HEADER = "X-FinRAG-Account"
ALGORITHM = "HS256"
_DEFAULT_SECRET = "finrag-dev-secret-change-me"
_DEFAULT_USER = "demo"
_DEFAULT_PASSWORD = "demo123"

_password_hash = PasswordHash.recommended()
router = APIRouter(prefix="/auth", tags=["auth"])


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, str(default)) or default)
    except ValueError:
        return default


def _secret() -> str:
    return (os.getenv("FINRAG_JWT_SECRET") or "").strip() or _DEFAULT_SECRET


def _demo_user() -> str:
    return (os.getenv("FINRAG_DEMO_USER") or _DEFAULT_USER).strip() or _DEFAULT_USER


def _demo_password() -> str:
    return (os.getenv("FINRAG_DEMO_PASSWORD") or _DEFAULT_PASSWORD).strip() or _DEFAULT_PASSWORD


def _token_minutes() -> int:
    # 默认 7 天：本地 demo 不想每小时重登；生产按需缩短。
    return max(1, _env_int("FINRAG_TOKEN_MINUTES", 60 * 24 * 7))


def _cookie_secure() -> bool:
    return (os.getenv("FINRAG_COOKIE_SECURE") or "").strip().lower() in {
        "1",
        "true",
        "yes",
        "on",
    }


def status() -> dict:
    """给 /version 用：不暴露密钥和密码。"""
    return {
        "enabled": True,
        "demo_user": _demo_user(),
        "token_minutes": _token_minutes(),
        "cookie_secure": _cookie_secure(),
        "secret_is_default": not bool((os.getenv("FINRAG_JWT_SECRET") or "").strip()),
    }


def log_status() -> None:
    if status()["secret_is_default"]:
        logger.warning(
            "FINRAG_JWT_SECRET 未设置，使用默认开发密钥；生产必须换成随机值"
        )
    logger.info(
        "JWT 登录已启用：token=%ss cookie_secure=%s",
        _token_minutes() * 60,
        _cookie_secure(),
    )


def _row_user(row) -> dict | None:
    if not row:
        return None
    return {"id": int(row[0]), "username": str(row[1])}


def _fetch_user(where: str, value) -> dict | None:
    """where 只允许 'username' / 'id'（内部常量，不拼用户输入）。"""
    assert where in ("username", "id")
    with cursor() as cur:
        if cur is None:
            return None
        try:
            version = ", credential_version" if personal_site() else ""
            cur.execute(
                f"SELECT id, username, password_hash{version} FROM users WHERE {where}=%s LIMIT 1",
                (value,),
            )
            row = cur.fetchone()
        except Exception:  # noqa: BLE001
            logger.exception("读取 users 失败")
            return None
    if not row:
        return None
    user = _row_user(row)
    if user is not None:
        user["password_hash"] = row[2] or ""
        if personal_site():
            if user["id"] != 1:
                return None
            user["credential_version"] = int(row[3])
    return user


def ensure_demo_user() -> None:
    """启动时保证 demo 用户存在且有 Argon2 哈希；只补空哈希，不覆盖已有密码。"""
    if personal_site():
        initial = os.getenv("FINRAG_DEMO_PASSWORD", "")
        with cursor() as cur:
            if cur is None:
                raise RuntimeError("个人书库数据库不可用")
            cur.execute("SELECT password_hash FROM users WHERE id=1")
            row = cur.fetchone()
            if not row:
                raise RuntimeError("找不到原书库读者，已停止初始化")
            if not row[0] and 15 <= len(initial) <= 128 and initial.strip():
                cur.execute(
                    "UPDATE users SET password_hash=%s WHERE id=1 AND password_hash IS NULL",
                    (_password_hash.hash(initial),),
                )
        return
    username = _demo_user()
    password = _demo_password()
    with cursor() as cur:
        if cur is None:
            logger.warning("数据库不可用，无法初始化 demo 用户")
            return
        try:
            cur.execute(
                "SELECT id, password_hash FROM users WHERE username=%s LIMIT 1",
                (username,),
            )
            row = cur.fetchone()
            if row is None:
                cur.execute(
                    "INSERT INTO users (username, password_hash) VALUES (%s, %s)",
                    (username, _password_hash.hash(password)),
                )
                logger.info("已创建 demo 用户：%s", username)
            elif not row[1]:
                cur.execute(
                    "UPDATE users SET password_hash=%s WHERE id=%s",
                    (_password_hash.hash(password), row[0]),
                )
                logger.info("已为 demo 用户写入密码哈希：%s", username)
        except Exception:  # noqa: BLE001
            logger.exception("初始化 demo 用户失败")


def authenticate(username: str, password: str) -> dict | None:
    user = _fetch_user("username", (username or "").strip())
    if not user:
        return None
    stored = user.pop("password_hash", "")
    if not stored:
        return None
    try:
        if not _password_hash.verify(password or "", stored):
            return None
    except Exception:  # noqa: BLE001
        logger.exception("密码校验失败")
        return None
    return user


def create_access_token(user: dict) -> str:
    now = datetime.now(UTC)
    payload = {
        "sub": str(user["id"]),
        "username": user["username"],
        "iat": now,
        "exp": now + timedelta(minutes=_token_minutes()),
    }
    if personal_site():
        payload["cv"] = user["credential_version"]
    return jwt.encode(payload, _secret(), algorithm=ALGORITHM)


def _public_user(user: dict) -> dict:
    if not personal_site():
        return user
    return {
        "id": user["id"], "username": user["username"], "local_owner": True,
        "personalized": user["credential_version"] > 0,
    }


def user_from_request(request: Request) -> dict | None:
    token = request.cookies.get(COOKIE_NAME)
    if not token:
        header = request.headers.get("Authorization", "")
        if header.lower().startswith("bearer "):
            token = header[7:].strip()
    if not token:
        return None
    try:
        payload = jwt.decode(token, _secret(), algorithms=[ALGORITHM])
    except jwt.PyJWTError:
        return None
    sub = payload.get("sub")
    try:
        uid = int(str(sub))
    except (TypeError, ValueError):
        return None
    user = _fetch_user("id", uid)
    if user is not None:
        if personal_site() and (
            uid != 1 or payload.get("cv", 0) != user["credential_version"]
            or payload.get("username") != user["username"]
        ):
            return None
        user.pop("password_hash", None)
        request.state.publication_identity = (uid, payload.get("exp"))
        request.state.credential_version = user.get("credential_version")
        return _public_user(user)
    return user


def confirm_account(request: Request, user: dict) -> None:
    values = request.headers.getlist(ACCOUNT_HEADER)
    if not values:
        return
    username = user.get("username")
    if not username or values != [quote(username, safe="!~*'()")]:
        raise HTTPException(
            status_code=409,
            detail="登录账号已变化，请刷新页面后重试。",
            headers={"X-FinRAG-Account-Changed": "1", "Cache-Control": "no-store"},
        )


def get_current_user(request: Request) -> dict:
    user = user_from_request(request)
    if user is None:
        raise HTTPException(
            status_code=401,
            detail="未登录或登录已过期",
            headers={"WWW-Authenticate": "Bearer"},
        )
    user.pop("password_hash", None)
    return user


@router.post("/login")
def login(payload: dict, response: Response):
    username = str((payload or {}).get("username") or "").strip()
    password = str((payload or {}).get("password") or "")
    if not username or not password:
        raise HTTPException(status_code=400, detail="用户名和密码都不能为空")
    user = authenticate(username, password)
    if user is None:
        raise HTTPException(
            status_code=401,
            detail="用户名或密码错误",
            headers={"WWW-Authenticate": "Bearer"},
        )
    token = create_access_token(user)
    response.headers["Cache-Control"] = "no-store"
    max_age = _token_minutes() * 60
    response.set_cookie(
        key=COOKIE_NAME,
        value=token,
        max_age=max_age,
        httponly=True,
        samesite="lax",
        secure=_cookie_secure(),
        path="/",
    )
    return {
        "ok": True,
        "user": _public_user(user),
        "expires_in": max_age,
    }


@router.post("/logout")
def logout(request: Request, response: Response):
    if ACCOUNT_HEADER in request.headers:
        confirm_account(request, get_current_user(request))
    response.delete_cookie(COOKIE_NAME, path="/")
    return {"ok": True}


@router.get("/me")
def me(response: Response, user: Annotated[dict, Depends(get_current_user)]):
    response.headers["Cache-Control"] = "no-store"
    return {"ok": True, "user": user}
