"""One question per approved passage. Only an explicit self-rating advances the schedule."""

from datetime import UTC, datetime, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import HTTPException

import practice_model
import practice_store as cards
from answer_evidence import digest
from practice_sources import Passage, resolve

_GAPS = (1, 3, 7, 14, 30)


def now():
    return datetime.now(UTC)


def _stamp(moment):
    return moment.astimezone(UTC).isoformat(timespec="microseconds")


def _zone(name: str):
    try:
        return ZoneInfo(name)
    except (ValueError, ZoneInfoNotFoundError, OSError):
        # Windows installations without the optional tzdata package.
        if name == "Asia/Shanghai":
            return timezone(timedelta(hours=8))
        if name == "UTC":
            return UTC
        raise HTTPException(422, "时区暂不可用，请改用协调世界时。") from None


def _reset(d, moment):
    d.update(status="answering", draft="", assisted=False, retry=False, disputed=False,
             hinted=False, revealed=False, feedback=None, answer=None, rating=None,
             due_at=None, started_at=_stamp(moment), attempts=[])


def _view(card: cards.Card, passage: Passage | None = None):
    d = card.data
    view = dict(id=card.id, version=card.version, status=d["status"], due_at=d["due_at"])
    if d["status"] == "abandoned":
        return view
    passage = passage or resolve(card.uid, d["locator"], saved=True)
    locator = passage.locator
    source = {k: locator[k] for k in ("sid", "turn_id", "source_id", "doc_id", "page")}
    source["title"] = passage.title
    task = practice_model.for_reader(d["task"], passage.text)
    feedback = d["status"] == "feedback"
    if feedback or (d["status"] == "answering" and d["revealed"]):
        source["text"] = passage.text
    return view | dict(
        source=source, question=task["question"], timezone=d["timezone"],
        self_check_only=task["criterion"] is None,
        draft=d["draft"], answer=d["answer"] if feedback else None,
        feedback=practice_model.comparison(d["feedback"], d["answer"], task, passage.text) if feedback else None,
        hint=task["hint"] if d["hinted"] and d["status"] == "answering" else None,
        assisted=d["assisted"], retry=d["retry"], disputed=d["disputed"], rating=d["rating"],
    )


def overview(uid: int):
    return cards.overview(uid, _stamp(now()))


def detail(uid: int, pid: str):
    return _view(cards.get(uid, pid))


def start(uid: int, body):
    _zone(body.timezone)
    passage = resolve(uid, body.model_dump())
    moment = now()
    source_key = digest(str(sorted(passage.locator.items())))
    data = dict(locator=passage.locator, timezone=body.timezone, task_version=1,
                creation=digest(body.model_dump_json()), events={}, history=[], calls=[],
                level=-1, created_at=_stamp(moment))
    card = cards.begin(uid, source_key, digest(body.event_id), data, _stamp(moment))
    if card.data.get("locator", passage.locator) != passage.locator:
        raise cards.conflict()
    if card.version:
        return _view(card, passage)
    card.lock_model(int(moment.timestamp()))
    d = card.data
    task, call = practice_model.generate(uid, "question", {"text": passage.text})
    passage = resolve(uid, d["locator"], saved=True)
    d["task"] = task
    d["calls"].append(call)
    _reset(d, now())
    card.commit(_stamp(now()))
    return _view(card, passage)


def _submit(card, passage, answer, moment):
    d = card.data
    attempt = dict(answered_at=_stamp(moment), assisted=d["assisted"], retry=d["retry"],
                   hinted=d["hinted"], revealed=d["revealed"],
                   elapsed_seconds=(moment - datetime.fromisoformat(d["started_at"])).total_seconds())
    task = practice_model.for_reader(d["task"], passage.text)
    material = practice_model.comparison_material(task, passage.text)
    if d["retry"] or not material:
        feedback = practice_model.self_check()
    else:
        card.lock_model(int(moment.timestamp()))
        feedback, call = practice_model.generate(card.uid, "feedback", material | {"answer": answer})
        resolve(card.uid, d["locator"], saved=True)
        d["calls"].append(call)
    attempt["kind"] = feedback["kind"]
    d["attempts"].append(attempt)
    d.update(status="feedback", feedback=feedback, answer=answer, draft="")


def _rate(d, rating, moment):
    if rating == "Again" or d["assisted"] or d["retry"]:
        level = 0
    else:
        level = min(d["level"] + 1, len(_GAPS) - 1)
    due = moment.astimezone(_zone(d["timezone"])) + timedelta(days=_GAPS[level])
    previous = d["history"][-1]["answered_at"] if d["history"] else None
    first = d["attempts"][0]["answered_at"]
    interval = (datetime.fromisoformat(first) - datetime.fromisoformat(previous)).total_seconds() if previous else None
    d["history"].append(dict(
        answered_at=first, rated_at=_stamp(moment), interval_seconds=interval,
        assisted=d["assisted"], retry=d["retry"], disputed=d["disputed"],
        attempts=d["attempts"], rating=rating, timezone=d["timezone"], due_at=_stamp(due),
    ))
    d.update(status="scheduled", level=level, rating=rating, due_at=_stamp(due),
             answer=None, feedback=None, draft="")


def _advance(card, passage, body, moment):
    d = card.data
    action = body.action
    phase = d["status"]
    if body.timezone:
        _zone(body.timezone)
        d["timezone"] = body.timezone
    if action == "skip":
        return
    if phase == "answering":
        if action == "draft":
            d["draft"] = body.draft
        elif action == "hint":
            d.update(assisted=True, hinted=True)
        elif action == "reveal":
            d.update(assisted=True, revealed=True)
        elif action == "submit":
            _submit(card, passage, body.answer.strip(), moment)
        else:
            raise cards.conflict()
    elif phase == "feedback":
        if action == "dispute" and not d["disputed"]:
            d.update(disputed=True, feedback=practice_model.self_check())
        elif action == "retry" and not d["retry"]:
            d.update(status="answering", retry=True, feedback=None, answer=None, draft="",
                     hinted=False, revealed=False, started_at=_stamp(moment))
        elif action == "rate":
            _rate(d, body.rating, moment)
        else:
            raise cards.conflict()
    elif phase == "scheduled" and action == "review" and moment >= datetime.fromisoformat(d["due_at"]):
        _reset(d, moment)
    else:
        raise cards.conflict()


def change(uid: int, pid: str, body):
    card = cards.get(uid, pid)
    d = card.data
    event = digest(body.event_id)
    signature = digest(body.model_dump_json())
    if prior := d["events"].get(event):
        if prior["signature"] != signature:
            raise cards.conflict()
        return _view(card)
    if body.version != card.version or d["status"] == "abandoned":
        raise cards.conflict()
    moment = now()
    passage = None
    if body.action == "abandon":
        card.data = d = dict(creation=d["creation"], status="abandoned", due_at=None, events={})
    else:
        passage = resolve(uid, d["locator"], saved=True)
        _advance(card, passage, body, moment)
    d["events"][event] = dict(signature=signature, action=body.action, at=_stamp(moment))
    card.commit(_stamp(now()))
    return _view(card, passage)
