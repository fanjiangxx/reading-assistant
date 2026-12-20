"""Keep Chat Completions report provenance until the per-run LangChain callback."""

from dataclasses import dataclass

from langchain_core.outputs import ChatGenerationChunk
from langchain_openai import ChatOpenAI
from pydantic import PrivateAttr


@dataclass(frozen=True, slots=True)
class _Report:
    completion_id: str | None
    counts: tuple[int, int] | None = None


def _report(chunk: dict) -> _Report:
    ident = chunk.get("id")
    if not isinstance(ident, str) or not ident.strip():
        return _Report(None)
    usage = chunk.get("usage")
    # Chat Completions include_usage declares one request-wide, empty-choices report.
    if chunk.get("choices") != [] or not isinstance(usage, dict):
        return _Report(ident)
    inp, out = usage.get("prompt_tokens"), usage.get("completion_tokens")
    if any(type(n) is not int or n < 0 for n in (inp, out)):
        return _Report(ident)
    total = usage.get("total_tokens")
    if total is not None and (type(total) is not int or total != inp + out):
        return _Report(ident)
    return _Report(ident, (inp, out))


class _TutorChunk(ChatGenerationChunk):
    _report: _Report = PrivateAttr()


class TutorChatOpenAI(ChatOpenAI):
    def _thinking_enabled(self):
        options = self.extra_body or {}
        return options.get("enable_thinking") is True or options.get("thinking") == {"type": "enabled"}

    def _get_request_payload(self, input_, **kwargs):
        payload = super()._get_request_payload(input_, **kwargs)
        if self._thinking_enabled() and payload.get("tools"):
            original = self._convert_input(input_).to_messages()
            for message, outgoing in zip(original, payload["messages"], strict=True):
                reason = message.additional_kwargs.get("reasoning_content")
                if reason and outgoing.get("tool_calls"):
                    outgoing["reasoning_content"] = reason
        return payload

    def _convert_chunk_to_generation_chunk(self, chunk, default_chunk_class, base_generation_info):
        report = _report(chunk)
        part = super()._convert_chunk_to_generation_chunk(chunk, default_chunk_class, base_generation_info)
        if part is None:
            return None
        # Preserve the provider's separate channel across one tool loop only.
        choices = chunk.get("choices")
        if choices and self._thinking_enabled():
            reason = (choices[0].get("delta") or {}).get("reasoning_content")
            if isinstance(reason, str) and reason:
                part.message.additional_kwargs["reasoning_content"] = reason
        result = _TutorChunk(message=part.message, generation_info=part.generation_info)
        result._report = report
        return result


@dataclass
class TutorReports:
    streamed: bool = False
    _id: str | None = None
    _counts: tuple[int, int] | None = None
    _conflict: bool = False

    def observe(self, chunk) -> None:
        if not isinstance(chunk, _TutorChunk):
            return
        self.streamed = True
        report = chunk._report
        if not self._id:
            self._id = report.completion_id
        if not self._id or self._id != report.completion_id:
            self._conflict = True
        if report.counts is not None:
            if self._counts is not None and self._counts != report.counts:
                self._conflict = True
            self._counts = report.counts

    def usage(self) -> dict | None:
        if self._conflict or self._counts is None:
            return None
        inp, out = self._counts
        return dict(input_tokens=inp, output_tokens=out, total_tokens=inp + out)
