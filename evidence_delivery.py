"""Evidence-dependent handoffs for one question, including a stop from another request."""

from contextvars import ContextVar

from fastapi.sse import ServerSentEvent

from active_corpus import Expired, binding, current
from metrics import ModelCall

_attempt = ContextVar("model_attempt", default=None)


def _authorize_attempt(request):
    if pending := _attempt.get():
        corpus, call = pending
        corpus.authorize()
        call.dispatched = True


class Completion(ModelCall):
    dispatched: bool = False

    def create(self, client, **options):
        corpus = current()
        if corpus is None:
            self.dispatched = True
            return client.chat.completions.create(**options)

        # The SDK reuses its HTTPX client for every retry. The hook holds no request state.
        http = client._client
        hooks = http.event_hooks["request"]
        if not hooks or hooks[-1] is not _authorize_attempt:
            preceding = [hook for hook in hooks if hook is not _authorize_attempt]
            http.event_hooks = {**http.event_hooks, "request": [*preceding, _authorize_attempt]}
        token = _attempt.set((corpus, self))
        try:
            return client.chat.completions.create(**options)
        finally:
            _attempt.reset(token)

    def finish(self, error=None):
        if self.dispatched:
            super().finish(error)


class Delivery:
    def __init__(self):
        self.corpus = binding()
        self.started = False

    def cancel(self):
        if self.corpus:
            self.corpus.cancelled.set()

    def check_event(self, event):
        if not self.corpus or not self.corpus.names:
            return
        if event == "token":
            self.corpus.authorize(continuation=self.started)
            self.started = True
        elif event in {"sources", "near_miss", "replace", "cite_warning", "end"}:
            self.corpus.authorize()

    def events(self, events):
        for event in events:
            if event.event == "evidence" and self.corpus and self.corpus.names:
                try:
                    self.corpus.authorize()
                except Expired:
                    yield ServerSentEvent(raw_data="error", event="done")
                    return
            yield event

    def persist(self, append, lease, text, fields, notice=None):
        corpus = self.corpus
        check = {}
        meta = fields.get("meta") or {}
        terminal = meta.get("interrupted") or meta.get("stopped")
        if corpus and corpus.names:
            check["before_write"] = corpus.prove if terminal else corpus.authorize
        args = dict(owner_id=lease.owner_id, parent=lease.parent)
        try:
            append(lease.sid, "assistant", text, lease.scope or "", hits=lease.hits, **args, **check, **fields)
        except Expired:
            if not terminal:
                raise
            text = "（已停止）" if meta.get("stopped") else notice or "（资料已变更或不可用，本轮已中断）"
            append(lease.sid, "assistant", text, lease.scope or "", hits=[], **args, **fields)
        return text
