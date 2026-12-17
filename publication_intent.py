"""Public intent keys address a single ledger row. Ownership stays with the ledger."""

import re

from fastapi.responses import JSONResponse

from job_state import Pending, digest

_KEY = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}")


def intent_job(request):
    if request is None:
        return None
    values = request.headers.getlist("Idempotency-Key")
    if not values:
        return None
    if len(values) != 1 or not _KEY.fullmatch(values[0]):
        raise ValueError
    return "op-" + digest("publication/v1/" + values[0])[:60]


def target_version(request):
    values = request.headers.getlist("X-Document-Version") if request else []
    if not values:
        return None
    if len(values) != 1 or not re.fullmatch("[a-f0-9]{64}", values[0]):
        raise ValueError
    return values[0]


def invalid_intent():
    return JSONResponse({"ok": False, "error": "操作信息无效，请刷新书库后重新确认。"}, status_code=400)


def mismatch():
    return JSONResponse({"ok": False, "error": "操作内容或资料版本不一致，请刷新书库后重新确认。"},
                        status_code=409)


def detailed_job(port, uid, job):
    info = port.status(uid, job, details=True)
    if not info:
        raise Pending
    return {**info["receipt"], "operation": info["operation"], "doc_id": info["doc_id"],
            "outcome": info["outcome"], "committed": info["outcome"] == "ready", "current": info["current"]}
