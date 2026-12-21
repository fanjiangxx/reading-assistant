"""Per-request call accounting at the synchronous Tutor graph boundary."""

from __future__ import annotations

import json
import re
from concurrent.futures import Future
from dataclasses import dataclass, field
from functools import wraps
from threading import Lock
from time import perf_counter

from langchain.agents.middleware import (
    AgentMiddleware,
    ModelCallLimitMiddleware,
    ToolCallLimitMiddleware,
)
from langchain.agents.middleware.model_call_limit import ModelCallLimitExceededError
from langchain.agents.middleware.tool_call_limit import ToolCallLimitExceededError
from langchain_core.callbacks import BaseCallbackHandler
from langchain_core.messages import AIMessage, AIMessageChunk
from langchain_core.messages.ai import add_ai_message_chunks
from langchain_core.tools import StructuredTool

from answer_contract import OUTPUT_LIMIT_NOTICE, OutputLimitError
from model_transport import model_issue

_TOOL_MARKUP = re.compile(
    r"<\s*/?\s*(?:[|｜]\s*)?(?:DSML(?:[|｜]|$)|invoke\b|tool[_▁ -]?(?:calls?(?:\b|[▁|｜])|c(?:al?)?$))", re.I
)


def has_tool_markup(text: str) -> bool:
    """Detect raw protocol fragments when a text-only completion is expected."""
    return bool(_TOOL_MARKUP.search(text))


_DIRECTIVE = r"(?:请|麻烦)?你?(?:帮我|给我|替我)?"
_SUBJECT = r"(?:话|内容|要点|重点|解释|回答|答案|总结|笔记|知识点)"
_SAVE_ACTION = re.compile(
    _DIRECTIVE
    + rf"(?:(?:把|将)(?:{_SUBJECT}|(?:这|上|刚才|前面|以上|以下|上述|本次|当前|刚刚|今天)"
    rf"(?:个|段|些|次|一段|面|一条|部分)?的?{_SUBJECT}?))?"
    r"(?:记下来|记下|保存|(?:保存|存|记|写)(?:为|成|到|入|作)?(?:这条|这篇|一条|一份|个|一篇)?(?:学习)?笔记)"
    r"(?:吧|一下)?[。！!]*"
)
_READ_ACTION = re.compile(
    _DIRECTIVE
    + r"先?(?:打开|阅读|查看|检索|查找|概括|总结|整理|提炼|梳理)"
    r"(?:(?:上面|下面|以上|上述|当前|前面|刚才|给定|指定)?的?"
    r"(?:[这那本该上下]|第)?(?:[一二三四五六七八九十百零\d]{1,5})?"
    r"(?:段|篇|章|节|份|页|些)?(?:[\u4e00-\u9fff]{1,2}的?)?"
    r"(?:段落|原文|材料|文本|内容|文章|要点|重点|资料|章节|段|章|节|页))?"
)
_JOIN = re.compile(r"[，,]?(?:并且|并|然后|再|接着|同时)|[、，,]")
_INDIRECT = re.compile(
    r"不|勿|别|未|没|若|如果|假如|除非|是否|能否|可能|希望|让|说|问|要求|提议|建议|转述|引用|指令|命令"
)


def _save_requested(text: str) -> bool:
    *prior, last = _JOIN.split("".join(text.split()))
    if not _SAVE_ACTION.fullmatch(last):
        return False
    return all(_READ_ACTION.fullmatch(action) and not _INDIRECT.search(action) for action in prior)


@dataclass
class CallLog:
    model_calls: int = 0
    requests: list[str] = field(default_factory=list)
    executions: list[str] = field(default_factory=list)
    results: list[str] = field(default_factory=list)
    searches: list[dict] = field(default_factory=list)
    usage: list[dict | None] = field(default_factory=list)
    first_answer_ms: float | None = None
    final_context: dict | None = None

    def mark_answer(self, started, text):
        if self.first_answer_ms is None and text.strip():
            self.first_answer_ms = round((perf_counter() - started) * 1000, 1)


class TutorOutputLimit(OutputLimitError):
    def __init__(self, calls: CallLog, partial: str):
        super().__init__()
        self.calls = calls
        self.partial = partial


class ToolInputs(BaseCallbackHandler):
    """LangChain 会修补未闭合的 JSON。执行前用原始参数确认工具指令完整。"""

    def __init__(self):
        self.chunks: list[AIMessageChunk] = []

    def on_llm_new_token(self, token, *, chunk=None, **kwargs):
        message = getattr(chunk, "message", None)
        if isinstance(message, AIMessageChunk) and message.tool_call_chunks:
            self.chunks.append(message)

    def complete(self, message: AIMessage) -> bool:
        if message.invalid_tool_calls:
            return False
        reason = message.response_metadata.get("finish_reason")
        if not self.chunks:
            return not message.tool_calls or reason in (None, "tool_calls")
        if reason != "tool_calls":
            return False
        raw = add_ai_message_chunks(*self.chunks).tool_call_chunks
        if len(raw) != len(message.tool_calls):
            return False
        try:
            return all(
                json.loads(part["args"] or "{}") == call["args"]
                for part, call in zip(raw, message.tool_calls, strict=True)
            )
        except json.JSONDecodeError:
            return False


class TutorFailure(RuntimeError):
    def __init__(self, status: str, calls: CallLog):
        self.status = status
        self.calls = calls
        messages = {
            "model_limit": "本轮已达到回答次数上限，请缩小问题范围后重试。",
            "tool_limit": "本轮已达到工具使用上限，请缩小问题范围后重试。",
            "write_denied": "请明确要求保存笔记后再试。",
        }
        super().__init__(messages.get(status, "本轮问答出错，请重试。"))


class TutorNoteFailure(TutorFailure):
    def __init__(self, failure, feedback):
        super().__init__(failure.status, failure.calls)
        if "save_note" in failure.calls.results and (not feedback or feedback.status != "unconfirmed"):
            self.note_status, notice = "incomplete", "本轮未完成，请先查看笔记列表，避免重复保存。"
        else:
            self.note_status, notice = feedback.status, feedback.notice
        self.args = (notice,)


@dataclass(frozen=True)
class NoteNotice:
    status: str
    message: str


def note_notice(error) -> NoteNotice | None:
    if isinstance(error, TutorNoteFailure):
        return NoteNotice(error.note_status, str(error))
    if isinstance(error, TutorOutputLimit) and "save_note" in error.calls.results:
        return NoteNotice("saved", OUTPUT_LIMIT_NOTICE + "\n\n笔记已保存，请先查看笔记列表，避免重复保存。")
    return None


class TutorBudget(AgentMiddleware):
    def __init__(self, text: str, rounds: int, tools: int):
        self.calls = CallLog()
        self.finish_reason: str | None = None
        self.inputs = ToolInputs()
        self.rounds = rounds
        self.tool_limit = tools
        self.can_save = _save_requested(text)
        self.question = text
        self.evidence = None
        self._lock = Lock()
        self._saves: dict[tuple[str, str], Future] = {}

    def middleware(self):
        return [
            ModelCallLimitMiddleware(run_limit=self.rounds, exit_behavior="error"),
            ToolCallLimitMiddleware(run_limit=self.tool_limit, exit_behavior="continue"),
            self,
        ]

    def wrap_model_call(self, request, handler):
        # continue 让同批剩余额度内的工具执行完，但越界后不能再发起模型请求。
        if len(self.calls.requests) > self.tool_limit:
            raise TutorFailure("tool_limit", self.calls)
        if (self.evidence is not None and not self.can_save and self.calls.model_calls == self.rounds - 1
                and self.calls.results and set(self.calls.results) == {"search_book"}
                and self.calls.requests == self.calls.results):
            request = self.evidence.prepare_final(request, self.question, self.calls)
        self.calls.model_calls += 1
        self.inputs.chunks.clear()
        self._saves.clear()
        response = handler(request)
        for message in response.result:
            if isinstance(message, AIMessage):
                self.calls.requests.extend(call["name"] for call in message.tool_calls)
                self.finish_reason = message.response_metadata.get("finish_reason")
                if self.calls.final_context and (message.tool_calls or message.invalid_tool_calls or has_tool_markup(message.text)):
                    raise TutorFailure("tool_error", self.calls)
                if self.finish_reason == "length":
                    raise TutorOutputLimit(self.calls, message.text)
                if self.calls.final_context and not message.text.strip():
                    raise TutorFailure("tool_error", self.calls)
                if not self.inputs.complete(message):
                    raise TutorFailure("tool_error", self.calls)
        return response

    def bind_tools(self, tools: list[StructuredTool]) -> list[StructuredTool]:
        return [self._tracked(t) for t in tools if self.can_save or t.name != "save_note"]

    def _tracked(self, tool: StructuredTool) -> StructuredTool:
        # 参数校验先于函数体，只有真正进入函数才算实调。
        @wraps(tool.func)
        def invoke(*args, **kwargs):
            with self._lock:
                if len(self.calls.executions) >= self.tool_limit:
                    raise TutorFailure("tool_limit", self.calls)
                self.calls.executions.append(tool.name)
            return tool.func(*args, **kwargs)

        if tool.name != "save_note":
            return tool.model_copy(update={"func": invoke})

        # Bind only after StructuredTool applies its schema, including ignored arguments.
        @wraps(tool.func)
        def save(title: str, body: str):
            key = title.strip() or "未命名笔记", body.strip()
            return self._save_once(key, invoke)

        return tool.model_copy(update={"func": save})

    def _save_once(self, key, invoke):
        pending = Future()
        with self._lock:
            owner = self._saves.setdefault(key, pending)
        if owner is not pending:
            content, _ = owner.result()
            return content, None
        try:
            result = invoke(*key)
        except BaseException as error:
            owner.set_exception(error)
            raise
        owner.set_result(result)
        return result

    def wrap_tool_call(self, request, handler):
        name = request.tool_call["name"]
        if name == "save_note" and not self.can_save:
            raise TutorFailure("write_denied", self.calls)
        if request.tool is None:
            raise TutorFailure("tool_error", self.calls)
        result = handler(request)
        if result.status == "error":
            raise TutorFailure("tool_error", self.calls)
        if name != "save_note" or result.artifact is not None:
            with self._lock:
                self.calls.results.append(name)
        return result

    def events(self, graph, messages, config):
        # A tools-disabled completion can still contain raw tool markup. Only release
        # its text after validation. Preserve valid partial output on length limits.
        held = []
        try:
            stream = graph.stream({"messages": messages}, config, stream_mode=["messages", "updates"], version="v2")
            for item in stream:
                if self.calls.final_context and item.get("type") == "messages":
                    token, meta = item["data"]
                    if (meta or {}).get("langgraph_node") == "model" and getattr(token, "content", None):
                        held.append(item)
                        continue
                yield item
            yield from held
        except TutorOutputLimit:
            yield from held
            raise
        except TutorFailure as exc:
            raise TutorFailure(exc.status, self.calls) from None
        except ModelCallLimitExceededError:
            status = "tool_limit" if len(self.calls.requests) > self.tool_limit else "model_limit"
            raise TutorFailure(status, self.calls) from None
        except ToolCallLimitExceededError:
            raise TutorFailure("tool_limit", self.calls) from None
        except Exception as exc:
            raise TutorFailure("error", self.calls) from model_issue(exc)
