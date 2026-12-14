"""Bridge to the same completed-turn and current-document checks as evidence review."""

from dataclasses import dataclass
from types import SimpleNamespace

from fastapi import HTTPException

from answer_evidence import digest


@dataclass(frozen=True)
class Passage:
    locator: dict
    text: str
    title: str
    page: int


def resolve(uid: int, selection: dict, *, saved: bool = False) -> Passage:
    from routers.evidence import Selection, _original, _selected

    sid, turn, source_id = (selection[k] for k in ("sid", "turn_id", "source_id"))
    try:
        _, graph = _original(uid, SimpleNamespace(sid=sid, turn_id=turn))
        scope = graph["scope"]
        if scope is not None and (not isinstance(scope, list) or not all(isinstance(s, str) for s in scope)):
            raise HTTPException(409, "无法核对原回答的资料范围，请重新提问。")
        sources = [s for s in graph["sources"] if s["id"] == source_id]
        if len(sources) != 1:
            raise HTTPException(409, "所选出处不可用，请重新选择。")
        source = sources[0]
        text = source["text"]
        if saved:
            quote = text[selection["offset"]:selection["stop"]]
        else:
            quote = selection.get("quote") or text
        window, = _selected(graph, [Selection(source_id=source_id, quote=quote)])
        offset = window["start"] - source["start"]
        locator = dict(
            sid=sid, turn_id=turn, source_id=source_id, doc_id=window["doc_id"],
            answer_version=graph["answer_version"], source_version=window["version"],
            chunk_id=window["chunk_id"], chunk_version=window["chunk_version"],
            offset=offset, stop=offset + len(window["text"]), start=window["start"],
            page=window["page"], selection_version=digest(window["text"]),
        )
        if saved and locator != selection:
            raise HTTPException(409, "资料有更新，请从最新回答重新练习。")
        return Passage(locator, window["text"], window["title"], window["page"])
    except HTTPException:
        raise
    except (KeyError, TypeError, ValueError, AttributeError, IndexError):
        raise HTTPException(409, "无法核对这段原文，请从新的回答进入。") from None
