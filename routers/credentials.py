"""Update the dedicated reader without changing ownership of any library object."""

import json
import re

import pymysql
from fastapi import APIRouter, HTTPException, Request, Response
from starlette.concurrency import run_in_threadpool

import auth
import db
import model_settings
import rate_limit
from routers.security import AUTHENTICATED

router = APIRouter(dependencies=AUTHENTICATED)
_INVALID = "请核对登录名和密码。"


def validate(name, password):
    if not isinstance(name, str) or not re.fullmatch(r"[\w.\-]{1,64}", name):
        raise HTTPException(400, "登录名可用汉字、字母、数字、下划线、短横线和点，最多 64 个字符。")
    if (
        not isinstance(password, str) or not 15 <= len(password) <= 128
        or not password.isprintable() or not password.strip()
    ):
        raise HTTPException(400, "新密码请使用 15 至 128 个字符。")
    if password.casefold() == name.casefold():
        raise HTTPException(400, "密码不能和登录名相同。")


async def _read(request):
    if request.headers.get("content-type", "").split(";")[0].strip().lower() != "application/json":
        raise HTTPException(415, _INVALID)
    data = bytearray()
    async for chunk in request.stream():
        if len(data) + len(chunk) > 8192:
            raise HTTPException(413, _INVALID)
        data.extend(chunk)
    try:
        payload = json.loads(data)
        if not isinstance(payload, dict) or set(payload) != {"username", "current_password", "new_password"}:
            raise ValueError
        for value in payload.values():
            if not isinstance(value, str) or not value or not value.isprintable():
                raise ValueError
    except (ValueError, RecursionError):
        raise HTTPException(400, _INVALID) from None
    return payload


def _change(current, revision, payload):
    name, password = payload["username"], payload["new_password"]
    validate(name, password)
    verified = auth.authenticate(current["username"], payload["current_password"])
    if not verified or verified["id"] != current["id"]:
        raise HTTPException(403, "当前密码不正确，账号没有修改。")
    if payload["current_password"] == password:
        raise HTTPException(400, "新密码需要与当前密码不同。")
    encoded = auth._password_hash.hash(password)
    try:
        with db.transaction() as cur:
            cur.execute(
                "UPDATE users SET username=%s, password_hash=%s, credential_version=credential_version+1 "
                "WHERE id=%s AND credential_version=%s",
                (name, encoded, current["id"], revision),
            )
            if cur.rowcount != 1:
                raise HTTPException(409, "登录信息已变化，请重新登录。")
    except HTTPException:
        raise
    except pymysql.err.IntegrityError:
        raise HTTPException(409, "无法使用这个登录名，请换一个试试。") from None
    except db.CommitUnknown:
        raise HTTPException(503, "保存结果未确认，请先用新登录信息重新登录。") from None
    except Exception:
        raise HTTPException(503, "暂时无法更新账号，请检查登录名或稍后重试。") from None
    model_settings.sessions.reset(current["id"])


@router.put("/auth/credentials")
async def update(request: Request):
    current = request.state.user
    if not db.personal_site() or current["id"] != 1:
        raise HTTPException(403, "只有个人书库的拥有者可以更改登录信息。")
    if (
        auth.ACCOUNT_HEADER not in request.headers
        or request.headers.get("origin") != str(request.base_url).rstrip("/")
        or request.headers.get("sec-fetch-site", "same-origin") != "same-origin"
    ):
        raise HTTPException(403, "请从当前账号的设置页面操作。")
    if not rate_limit.check(f"credentials:{current['id']}")[0]:
        raise HTTPException(429, "操作太频繁，请稍后重试。")
    payload = await _read(request)
    await run_in_threadpool(_change, current, request.state.credential_version, payload)
    response = Response(status_code=204, headers={"Cache-Control": "no-store"})
    response.delete_cookie(auth.COOKIE_NAME, path="/")
    return response
