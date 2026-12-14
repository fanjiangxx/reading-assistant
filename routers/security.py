from fastapi import Depends, HTTPException, Request
from fastapi.responses import JSONResponse

import auth
from session_store import session_visible


class AuthenticationRequired(Exception):
    pass


def require_session(user: dict, session_id: str) -> None:
    if not isinstance(session_id, str) or not session_visible(session_id.strip(), user["id"]):
        raise HTTPException(status_code=404, detail="找不到该会话。")


async def require_user(request: Request) -> None:
    user = auth.user_from_request(request)
    if user is None:
        raise AuthenticationRequired
    auth.confirm_account(request, user)
    if sid := request.query_params.get("session_id"):
        require_session(user, sid)
    request.state.user = user


async def unauthenticated_response(request: Request, exc: AuthenticationRequired) -> JSONResponse:
    return JSONResponse(
        {"ok": False, "error": "未登录，请先登录。"},
        status_code=401,
        headers={"WWW-Authenticate": "Bearer"},
    )


AUTHENTICATED = [Depends(require_user)]
