"""User-scoped, expiring model overrides. No database or client-side credentials."""

import os
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from threading import Lock, Timer
from time import monotonic

from pydantic import SecretStr

from thinking_mode import supported_scopes

ALLOWED_BASE_URLS = (
    "https://dashscope.aliyuncs.com/compatible-mode/v1",
    "https://dashscope-intl.aliyuncs.com/compatible-mode/v1",
    "https://api.deepseek.com",
    "https://api.deepseek.com/v1",
    "https://api.openai.com/v1",
    "https://api.moonshot.cn/v1",
    "https://open.bigmodel.cn/api/paas/v4",
)
_SESSION_SECONDS = 3600
_MODEL = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9._:/-]{0,127}")
_KEY = re.compile(r"[!-~]{1,512}")


class InvalidSettings(ValueError):
    pass


class SettingsChanged(RuntimeError):
    pass


def _public_model(model: str, key: str) -> str:
    if not _MODEL.fullmatch(model) or model.lower().startswith("sk-") or "://" in model:
        return ""
    if key and key in model:
        return ""
    return model


@dataclass(frozen=True, slots=True)
class Connection:
    base_url: str
    model: str
    key: SecretStr = field(repr=False)
    custom: bool = False

    @property
    def ready(self) -> bool:
        return bool(self.base_url and self.model and _KEY.fullmatch(self.key.get_secret_value()))

    def public(self) -> dict:
        scopes = supported_scopes(self)
        return {
            **({"thinking_scopes": scopes} if scopes else {}),
            "source": "custom" if self.custom else "default",
            "base_url": self.base_url,
            "model": self.model,
            "has_key": bool(self.key),
            "allowed_base_urls": list(ALLOWED_BASE_URLS),
            "persistence": "session",
            "scopes": ["ask", "tutor", "practice"],
        }


def default_connection() -> Connection:
    base = os.getenv("DEEPSEEK_BASE_URL", "").strip().removesuffix("/")
    key = os.getenv("DEEPSEEK_API_KEY", "").strip()
    model = _public_model(os.getenv("FINRAG_MODEL", "").strip(), key)
    return Connection(base if base in ALLOWED_BASE_URLS else "", model, SecretStr(key))


def candidate(body: dict) -> Connection:
    if body.keys() != {"base_url", "model", "api_key"} or not all(isinstance(v, str) for v in body.values()):
        raise InvalidSettings
    base = body["base_url"].strip().removesuffix("/")
    key = body["api_key"]
    model = _public_model(body["model"].strip(), key)
    if base not in ALLOWED_BASE_URLS or not model or not _KEY.fullmatch(key):
        raise InvalidSettings
    return Connection(base, model, SecretStr(key), custom=True)


@dataclass(slots=True)
class _Entry:
    connection: Connection
    deadline: float
    timer: Timer


class ModelSessions:
    def __init__(self):
        self._lock = Lock()
        self._entries: dict[int, _Entry] = {}
        self._pending: dict[int, object] = {}

    def _forget(self, uid: int) -> None:
        entry = self._entries.pop(uid, None)
        if entry:
            entry.timer.cancel()

    def _expire(self, uid: int, deadline: float) -> None:
        with self._lock:
            entry = self._entries.get(uid)
            if entry and entry.deadline == deadline:
                self._forget(uid)

    def _active(self, uid: int) -> Connection | None:
        entry = self._entries.get(uid)
        if entry and entry.deadline <= monotonic():
            self._forget(uid)
            return None
        return entry.connection if entry else None

    def custom(self, uid: int) -> Connection | None:
        with self._lock:
            return self._active(uid)

    def current(self, uid: int) -> Connection:
        return self.custom(uid) or default_connection()

    def reset(self, uid: int) -> Connection:
        with self._lock:
            self._pending.pop(uid, None)
            self._forget(uid)
        return default_connection()

    def replace(self, uid: int, new: Connection, probe: Callable[[Connection], None]) -> None:
        ticket = object()
        with self._lock:
            for old in (self._active(uid), default_connection()):
                if old and old.key and (
                    (old.base_url != new.base_url and old.key == new.key)
                    or old.key.get_secret_value() in new.model
                ):
                    raise InvalidSettings
            self._pending[uid] = ticket
        try:
            probe(new)
            with self._lock:
                if self._pending.get(uid) is not ticket:
                    raise SettingsChanged
                deadline = monotonic() + _SESSION_SECONDS
                timer = Timer(_SESSION_SECONDS, self._expire, (uid, deadline))
                timer.daemon = True
                timer.start()
                self._forget(uid)
                self._entries[uid] = _Entry(new, deadline, timer)
        finally:
            with self._lock:
                if self._pending.get(uid) is ticket:
                    self._pending.pop(uid)


sessions = ModelSessions()
