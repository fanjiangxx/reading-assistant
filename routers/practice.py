"""Practice endpoints for the existing authenticated FastAPI application."""

from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

import auth
import practice_service
import rate_limit
from routers.security import AUTHENTICATED

router = APIRouter(prefix="/practice", dependencies=AUTHENTICATED)
Zone = Annotated[str, Field(pattern=r"^[A-Za-z0-9_+\-/]{1,80}$")]
Event = Annotated[str, Field(pattern=r"^[A-Za-z0-9_\-]{1,96}$")]


class Start(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    sid: str = Field(min_length=1, max_length=128)
    turn_id: str = Field(min_length=1, max_length=128)
    source_id: str = Field(min_length=1, max_length=512)
    quote: str | None = Field(default=None, min_length=1, max_length=6000)
    event_id: Event
    timezone: Zone = "UTC"

    @model_validator(mode="after")
    def validate_selection(self):
        if self.quote is not None and not self.quote.strip():
            raise ValueError
        return self


class Change(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    action: Literal["draft", "hint", "reveal", "submit", "retry", "dispute", "rate", "skip", "review", "abandon"]
    version: int = Field(ge=1)
    event_id: Event
    timezone: Zone | None = None
    draft: str | None = Field(default=None, max_length=4000)
    answer: str | None = Field(default=None, min_length=1, max_length=4000)
    rating: Literal["Again", "Hard", "Good", "Easy"] | None = None

    @model_validator(mode="after")
    def validate_action(self):
        field = {"draft": "draft", "submit": "answer", "rate": "rating"}.get(self.action)
        supplied = self.model_fields_set & {"answer", "draft", "rating"}
        if supplied != ({field} if field else set()) or (field and getattr(self, field) is None):
            raise ValueError
        if self.answer is not None and not self.answer.strip():
            raise ValueError
        return self


def _account(request: Request, response: Response) -> int:
    origin = request.headers.get("origin")
    if (
        request.headers.get("sec-fetch-site", "same-origin") not in {"same-origin", "none"}
        or (origin is not None and origin != str(request.base_url).rstrip("/"))
        or (request.cookies.get(auth.COOKIE_NAME) and auth.ACCOUNT_HEADER not in request.headers)
    ):
        raise HTTPException(403, "请从当前页面操作。")
    uid = request.state.user["id"]
    allowed, _ = rate_limit.check(f"user:{uid}")
    if not allowed:
        raise HTTPException(429, "操作太频繁，请稍后再试。")
    response.headers["Cache-Control"] = "no-store"
    return uid


async def _body(request: Request) -> Start | Change:
    if request.headers.get("content-type", "").split(";")[0].strip().lower() != "application/json":
        raise HTTPException(415, "请使用练习页面提交。")
    raw = bytearray()
    async for chunk in request.stream():
        if len(raw) + len(chunk) > 48 * 1024:
            raise HTTPException(413, "内容太长，请缩短后重试。")
        raw.extend(chunk)
    schema = Change if "pid" in request.path_params else Start
    try:
        return schema.model_validate_json(raw)
    except ValidationError:
        raise HTTPException(422, "请检查所选出处、讲解内容和操作后重试。") from None


Owner = Annotated[int, Depends(_account)]


@router.get("")
def overview(uid: Owner):
    return practice_service.overview(uid)


@router.get("/{pid}")
def detail(uid: Owner, pid: str):
    return practice_service.detail(uid, pid)


@router.post("")
def start(uid: Owner, body: Annotated[Start, Depends(_body)]):
    return practice_service.start(uid, body)


@router.post("/{pid}")
def change(uid: Owner, pid: str, body: Annotated[Change, Depends(_body)]):
    return practice_service.change(uid, pid, body)
