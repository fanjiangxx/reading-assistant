"""A bounded journal of observations, never a reconstruction from citations."""

import re
from threading import Lock

_LIMIT = 24
_REQUEST = {
    "search_book": "请求检索资料",
    "open_passage": "请求打开原文",
    "list_notes": "请求查看笔记",
    "save_note": "请求保存笔记",
    "quiz_or_feynman": "请求整理要点",
}
_OTHER_RESULTS = {
    "list_notes": "已查看笔记列表",
    "save_note": "已保存笔记",
    "quiz_or_feynman": "已整理要点",
}
_EVIDENCE = {"search_book": "search", "open_passage": "open"}


def _reported(name, label):
    # The tutor exposes result labels but no structured outcome or call ID.
    if name == "search_book":
        if label == "没有找到片段":
            return "empty", "没有找到片段"
        if re.fullmatch(r"找到 [1-9][0-9]* 个片段", label):
            return "returned", "检索返回片段"
    elif name == "open_passage":
        if label == "未打开原文":
            return "unavailable", "未打开原文"
        if re.fullmatch(r"打开第 [1-9][0-9]* 页", label):
            return "opened", "已打开原文"
    elif label == _OTHER_RESULTS.get(name):
        return "reported", _OTHER_RESULTS[name]
    return "unknown", "已收到操作结果，具体状态待核对"


class ActionLog:
    def __init__(self):
        self._items = []
        self._truncated = False
        self._lock = Lock()

    def record(self, action, status):
        with self._lock:
            if len(self._items) == _LIMIT:
                self._truncated = True
            else:
                self._items.append({"action": action, "status": status})

    def retrieval(self, meta):
        rows = meta.get("retrieved")
        if isinstance(rows, list):
            self.record("search", "returned" if rows else "empty")

    def tutor_step(self, event):
        name = event.get("name")
        kind = event.get("step_type")
        if not isinstance(name, str) or name not in _REQUEST:
            name = ""
        if not name or kind not in ("tool_call", "tool_result"):
            return dict(type=None, name=name, args={}, preview="", label="操作状态未记录")
        if kind == "tool_call":
            status, label = "requested", _REQUEST[name]
        else:
            raw = event.get("label")
            status, label = _reported(name, raw if isinstance(raw, str) else "")
        if name in _EVIDENCE:
            self.record(_EVIDENCE[name], status)
        preview = label if kind == "tool_result" else ""
        return dict(type=kind, name=name, args={}, preview=preview, label=label)

    def attach(self, parent, fields):
        if not parent or not parent.question_id:
            return fields
        with self._lock:
            if not self._items:
                return fields
            snapshot = {"items": list(self._items), "truncated": self._truncated}
        return {**fields, "meta": {**(fields.get("meta") or {}), "actions_v1": snapshot}}
