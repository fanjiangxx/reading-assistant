"""Resolve the protocol from the actual provider and model, once per question."""

import os
from contextlib import contextmanager, nullcontext
from contextvars import ContextVar
from dataclasses import dataclass

from langsmith import tracing_context

_DASHSCOPE = {"https://dashscope.aliyuncs.com/compatible-mode/v1",
              "https://dashscope-intl.aliyuncs.com/compatible-mode/v1"}
_FLASH = {"deepseek-v4.1-flash", "deepseek-v4.1-flash-1214", "deepseek-v4.1-flash-1017"}
_DIRECT = {"https://api.deepseek.com", "https://api.deepseek.com/v1"}


def protocol(base_url, model):
    base = str(base_url).rstrip("/")
    if base in _DASHSCOPE and model in _FLASH | {"deepseek-v4-pro"}:
        return "dashscope"
    if base in _DIRECT and model in {"deepseek-v4-pro", "deepseek-v4-flash", "deepseek-v4.1-flash"}:
        return "deepseek"
    return None


def supported_scopes(connection):
    if not connection.ready:
        return []
    tutor = connection.model if connection.custom else os.getenv("FINRAG_TUTOR_MODEL") or connection.model
    return [scope for scope, name in [("ask", connection.model), ("tutor", tutor)]
            if protocol(connection.base_url, name.strip())]


@dataclass(frozen=True)
class Thinking:
    provider: str | None = None
    enabled: bool = False
    public: bool = False

    def options(self, *, rewrite=False):
        enabled = self.enabled and not rewrite
        if self.provider == "dashscope":
            return {"extra_body": {"enable_thinking": enabled}}
        if self.provider == "deepseek":
            result = {"extra_body": {"thinking": {"type": "enabled" if enabled else "disabled"}}}
            if enabled:
                result["reasoning_effort"] = "high"
            return result
        return {}


def model_name(*, tutor=False):
    override = os.getenv("FINRAG_TUTOR_MODEL") if tutor else None
    return (override or os.getenv("FINRAG_MODEL", "")).strip()


def resolve(connection=None, *, tutor=False, preference=None):
    if connection is not None:
        provider = protocol(getattr(connection.client, "base_url", ""), connection.name)
    else:
        provider = protocol(os.getenv("DEEPSEEK_BASE_URL", "").strip(), model_name(tutor=tutor))
    enabled = bool(provider and preference != "off")
    # Third-party overrides never opt into publishing their extra fields.
    return Thinking(provider, enabled, enabled and preference == "on" and connection is None)


_active = ContextVar("answer_thinking", default=None)


def current(connection=None, *, tutor=False):
    return _active.get() or resolve(connection, tutor=tutor)


@contextmanager
def for_chunk(mode):
    # Streaming responses may advance on different worker threads.
    token = _active.set(mode)
    try:
        yield
    finally:
        _active.reset(token)


def stream_reader(request, connection, endpoint, events):
    """Capture settings once. Scope them to each iteration, never across an SSE yield."""
    preference = getattr(request, "headers", {}).get("X-Zhiye-Thinking")
    mode = resolve(connection, tutor=endpoint == "tutor", preference=preference)

    def advance():
        private = connection is not None or mode.enabled
        with for_chunk(mode), tracing_context(enabled=False) if private else nullcontext():
            return next(events, None)

    return advance
