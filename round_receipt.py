"""Confirmed per-question events. Delivery and database commit are separate."""

from dataclasses import dataclass
from hashlib import sha256

from fastapi.sse import ServerSentEvent


@dataclass(frozen=True)
class StopResult:
    sid: str
    status: str
    digest: str = ""
    question_id: str = ""


def start_turn(lease, text, **kwargs):
    history = lease.start(text, **kwargs)
    if lease.issue:
        return None
    if lease.parent and lease.parent.question_id:
        yield ServerSentEvent(event="turn", data={"question_id": lease.parent.question_id})
    return history


def saved_reply(parent, text, meta):
    if not parent or not parent.question_id:
        return None
    receipt = {
        "question_id": parent.question_id,
        "answer_version": sha256(text.strip().encode()).hexdigest(),
    }
    if graph := (meta or {}).get("evidence_v1"):
        receipt["turn_id"] = graph["turn_id"]
    if actions := (meta or {}).get("actions_v1"):
        receipt["actions_v1"] = actions
    return receipt


def with_receipt(events, lease):
    sent = False
    for event in events:
        if not sent and (receipt := lease.receipt):
            # A withheld graph ends with an error. Never announce its saved copy as recoverable.
            trigger = "evidence" if "turn_id" in receipt else "done"
            if event.event == trigger:
                yield ServerSentEvent(event="receipt", data=receipt)
                sent = True
        yield event
