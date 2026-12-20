"""Authenticated model service settings."""

import json
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, Response

import auth
import rate_limit
from model_settings import (
    Connection,
    InvalidSettings,
    SettingsChanged,
    candidate,
    sessions,
)
from model_transport import ModelUnavailable, probe

router = APIRouter(prefix="/settings/model")
_INVALID = "请检查服务地址、模型名和新密钥后重试。"
_CHANGED = "连接设置已变化，请刷新后重试。"


def _owner(request: Request, response: Response, user: Annotated[dict, Depends(auth.get_current_user)]) -> int:
    auth.confirm_account(request, user)
    origin = request.headers.get("origin")
    if (
        request.headers.get("sec-fetch-site", "same-origin") not in {"same-origin", "none"}
        or (origin is not None and origin != str(request.base_url).rstrip("/"))
    ):
        raise HTTPException(403, "请从当前页面操作。")
    uid = user["id"]
    allowed, _ = rate_limit.check(f"user:{uid}")
    if not allowed:
        raise HTTPException(429, "操作太频繁，请稍后再试。")
    response.headers["Cache-Control"] = "no-store"
    return uid


def _unique_fields(pairs: list[tuple]) -> dict:
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError
    return fields


async def _payload(request: Request) -> dict:
    if request.headers.get("content-type", "").split(";")[0].strip().lower() != "application/json":
        raise HTTPException(415, "请使用设置页面提交。")
    raw = bytearray()
    async for chunk in request.stream():
        if len(raw) + len(chunk) > 8192:
            raise HTTPException(413, "输入内容过长，请检查后重试。")
        raw.extend(chunk)
    try:
        body = json.loads(raw, object_pairs_hook=_unique_fields)
    except (ValueError, RecursionError):
        raise HTTPException(400, _INVALID) from None
    if not isinstance(body, dict):
        raise HTTPException(400, _INVALID)
    return body


def _test(connection: Connection) -> None:
    if not connection.ready:
        raise HTTPException(400, "当前连接不可用，请填写支持的服务地址、模型名和新密钥。")
    try:
        probe(connection)
    except ModelUnavailable as exc:
        raise HTTPException(502, str(exc), headers={"X-Model-Issue": exc.reason}) from None


Owner = Annotated[int, Depends(_owner)]
Payload = Annotated[dict, Depends(_payload)]


@router.get("")
def current(uid: Owner):
    return sessions.current(uid).public()


@router.put("")
def save(uid: Owner, body: Payload):
    try:
        new = candidate(body)
        sessions.replace(uid, new, _test)
    except InvalidSettings:
        raise HTTPException(400, _INVALID) from None
    except SettingsChanged:
        raise HTTPException(409, _CHANGED) from None
    return new.public()


@router.post("/test")
def test_current(uid: Owner, body: Payload):
    if body:
        raise HTTPException(400, "请先保存要测试的设置。")
    connection = sessions.current(uid)
    _test(connection)
    if connection != sessions.current(uid):
        raise HTTPException(409, _CHANGED)
    return connection.public()


@router.delete("")
def restore(uid: Owner):
    return sessions.reset(uid).public()
