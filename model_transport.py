"""Keep the credential at the transport boundary, outside SDK and tracing state."""

import json
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass

import httpx
from openai import APIConnectionError, APIStatusError, APITimeoutError, OpenAI
from pydantic import SecretStr

import metrics
from model_settings import ALLOWED_BASE_URLS, Connection, default_connection, sessions

_PROBE_TIMEOUT = 10.0
_BUFFER_LIMIT = 64 * 1024
_FRAGMENT_LENGTH = 6


_NOTICES = {
    "configuration": "模型配置不完整，请到设置中的模型服务检查连接。",
    "authentication": "模型服务未通过认证，请核对模型密钥。",
    "permission": "模型服务拒绝访问，请核对账号的模型权限。",
    "billing": "模型服务要求付费，请查看服务商的余额和账单。",
    "rate": "模型服务限制了请求，请稍后再试或检查用量限制。",
    "endpoint": "找不到模型或接口，请核对服务地址和模型名。",
    "parameters": "模型服务不接受本次请求，请检查模型名和参数兼容性。",
    "timeout": "模型服务响应超时，请稍后再试。",
    "network": "无法连接模型服务，请检查服务地址和网络。",
    "provider": "模型服务暂时不可用，请稍后再试。",
    "response": "未获得可用的模型回复，请在设置中测试连接。",
}


class ModelUnavailable(RuntimeError):
    def __init__(self, reason="response"):
        self.reason = reason if reason in _NOTICES else "response"
        super().__init__(_NOTICES[self.reason])


def _status_reason(status: int) -> str:
    return {
        400: "parameters", 401: "authentication", 402: "billing", 403: "permission",
        404: "endpoint", 408: "timeout", 422: "parameters", 429: "rate", 504: "timeout",
    }.get(status, "provider" if status >= 500 else "response")


def model_issue(error) -> ModelUnavailable | None:
    # The SDK wraps transport failures. Never copy exception text, response or headers.
    if isinstance(error, ModelUnavailable):
        return error
    if isinstance(error, Exception) and isinstance(error.__cause__, ModelUnavailable):
        return error.__cause__
    if isinstance(error, APIStatusError):
        return ModelUnavailable(_status_reason(error.status_code))
    if isinstance(error, APIConnectionError):
        return ModelUnavailable("timeout" if isinstance(error, APITimeoutError) else "network")
    return None


def _transport_issue(exc: Exception) -> ModelUnavailable:
    if isinstance(exc, httpx.TimeoutException):
        return ModelUnavailable("timeout")
    if isinstance(exc, httpx.TransportError):
        return ModelUnavailable("network")
    return ModelUnavailable()


class _OutputGuard:
    def __init__(self, secret: SecretStr):
        self._secret = secret
        self._tails: dict[tuple, str] = {}
        self.pending = False

    def _piece(self, channel: tuple, value: str) -> None:
        if not value:
            return
        key = self._secret.get_secret_value()
        text = self._tails.pop(channel, "") + value
        width = min(_FRAGMENT_LENGTH, len(key))
        if any(text[i:i + width] in key for i in range(len(text) - width + 1)):
            raise ModelUnavailable
        for size in range(min(width - 1, len(text)), 0, -1):
            if text[-size:] in key:
                self._tails[channel] = text[-size:]
                self.pending = True
                break

    def _inspect(self, channel: tuple, value) -> None:
        if isinstance(value, str):
            self._piece(channel, value)
        elif isinstance(value, dict):
            for name, part in value.items():
                if name not in {"role", "type", "index"}:
                    self._inspect((*channel, name), part)
        elif isinstance(value, list):
            for i, part in enumerate(value):
                index = part.get("index", i) if isinstance(part, dict) else i
                self._inspect((*channel, index), part)

    def checked(self, raw: bytearray | str) -> dict:
        self.pending = False
        data = json.loads(raw)
        if not isinstance(data, dict) or data.get("error"):
            raise ModelUnavailable
        key = self._secret.get_secret_value()
        if json.dumps(key)[1:-1] in json.dumps(data, ensure_ascii=False):
            raise ModelUnavailable
        for i, choice in enumerate(data.get("choices") or []):
            index = choice.get("index", i)
            for name in ("delta", "message", "text"):
                self._inspect((index, name), choice.get(name))
        return data


class _CheckedStream(httpx.SyncByteStream):
    def __init__(self, response: httpx.Response, key: SecretStr):
        self.response = response
        self.guard = _OutputGuard(key)

    def __iter__(self) -> Iterator[bytes]:
        pending = bytearray()
        try:
            for line in self.response.iter_lines():
                if not line.startswith("data:"):
                    continue
                data = line[5:].strip()
                pending.extend((line + "\n\n").encode())
                if data != "[DONE]":
                    self.guard.checked(data)
                    if self.guard.pending:
                        if len(pending) > _BUFFER_LIMIT:
                            raise ModelUnavailable
                        continue
                yield bytes(pending)
                pending.clear()
            if pending:
                yield bytes(pending)
        except Exception as exc:
            raise _transport_issue(exc) from None
        finally:
            self.close()

    def close(self) -> None:
        self.response.close()


class _ResponseTransport(httpx.HTTPTransport):
    def __init__(self, key: SecretStr, *, testing: bool = False):
        if not key:
            raise ModelUnavailable
        super().__init__(trust_env=False, retries=0)
        self._key = key
        self._testing = testing

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        try:
            response = super().handle_request(request)
        except Exception as exc:
            raise _transport_issue(exc) from None
        if response.status_code != 200:
            response.close()
            if self._testing or response.status_code < 400:
                raise ModelUnavailable(_status_reason(response.status_code))
            # Preserve SDK status handling without forwarding the upstream payload.
            return httpx.Response(response.status_code, json={"error": "model request failed"})
        if not self._testing and "text/event-stream" in response.headers.get("content-type", ""):
            return httpx.Response(
                200, headers={"content-type": "text/event-stream"},
                stream=_CheckedStream(response, self._key),
            )
        try:
            limit = _BUFFER_LIMIT if self._testing else 2 * 1024 * 1024
            raw = bytearray()
            for part in response.iter_bytes():
                if len(raw) + len(part) > limit:
                    raise ModelUnavailable
                raw.extend(part)
            return httpx.Response(200, json=_OutputGuard(self._key).checked(raw))
        except Exception as exc:
            raise _transport_issue(exc) from None
        finally:
            response.close()


class _ModelTransport(_ResponseTransport):
    def __init__(self, connection: Connection, *, testing: bool):
        if connection.base_url not in ALLOWED_BASE_URLS or not connection.ready:
            raise ModelUnavailable
        super().__init__(connection.key, testing=testing)
        self._endpoint = connection.base_url + "/chat/completions"

    def handle_request(self, request: httpx.Request) -> httpx.Response:
        if request.method != "POST" or str(request.url) != self._endpoint:
            raise ModelUnavailable
        outbound = httpx.Request(
            "POST", self._endpoint, content=request.read(), extensions=request.extensions,
            headers={
                "Authorization": "Bearer " + self._key.get_secret_value(),
                "Content-Type": "application/json",
                "Accept": request.headers.get("accept", "application/json"),
                "Accept-Encoding": "identity",
            },
        )
        return super().handle_request(outbound)


def _http(connection: Connection, timeout: float, *, testing: bool = False) -> httpx.Client:
    return httpx.Client(
        transport=_ModelTransport(connection, testing=testing),
        timeout=timeout, follow_redirects=False, trust_env=False,
    )


def project_http() -> httpx.Client:
    connection = default_connection()
    if connection.ready:
        return _http(connection, 600.0)
    return httpx.Client(
        transport=_ResponseTransport(connection.key), follow_redirects=False, trust_env=False,
    )


def probe(connection: Connection) -> None:
    body = {"model": connection.model, "messages": [{"role": "user", "content": "请只回复 OK。"}],
            "stream": False}
    try:
        with _http(connection, _PROBE_TIMEOUT, testing=True) as client:
            model = "custom" if connection.custom else connection.model
            with metrics.ModelCall("probe", model) as call:
                data = client.post(connection.base_url + "/chat/completions", json=body).json()
                call.observe(data)
                choice = data["choices"][0]
                message = choice["message"]
                content = message["content"]
                if (
                    choice.get("finish_reason") not in {None, "stop"}
                    or message.get("refusal")
                    or message.get("role", "assistant") != "assistant"
                    or not isinstance(content, str)
                    or not content.strip()
                ):
                    raise ModelUnavailable
    except ModelUnavailable:
        raise
    except Exception:
        raise ModelUnavailable from None


@dataclass(frozen=True, slots=True)
class RequestModel:
    name: str
    client: OpenAI


@contextmanager
def request_model(uid: int | None) -> Iterator[RequestModel | None]:
    connection = sessions.custom(uid) if uid is not None else None
    if not connection:
        yield None
        return
    with _http(connection, 60.0) as http:
        client = OpenAI(
            base_url=connection.base_url, api_key="transport-managed",
            http_client=http, max_retries=0,
        )
        yield RequestModel(connection.model, client)
