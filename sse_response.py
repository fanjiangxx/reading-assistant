"""Bounded SSE transport for the synchronous chat generators."""

import json
from collections.abc import Generator

import anyio
from anyio.streams.memory import MemoryObjectReceiveStream, MemoryObjectSendStream
from fastapi.encoders import jsonable_encoder
from fastapi.sse import KEEPALIVE_COMMENT, ServerSentEvent, format_sse_event
from starlette.concurrency import iterate_in_threadpool, run_in_threadpool
from starlette.responses import StreamingResponse
from starlette.types import Receive, Scope, Send

_EVENT_SCHEMA = {
    "type": "object",
    "properties": {
        "data": {"type": "string"},
        "event": {"type": "string"},
        "id": {"type": "string"},
        "retry": {"type": "integer", "minimum": 0},
    },
}
EVENT_RESPONSES = {200: {"content": {"text/event-stream": {"itemSchema": _EVENT_SCHEMA}}}}


def _encode(item: ServerSentEvent) -> bytes:
    data = item.raw_data
    if data is None and item.data is not None:
        value = item.data
        data = value.model_dump_json() if hasattr(value, "model_dump_json") else json.dumps(jsonable_encoder(value))
    return format_sse_event(data_str=data, event=item.event, id=item.id, retry=item.retry, comment=item.comment)


async def _producer(events: Generator[ServerSentEvent], output: MemoryObjectSendStream[bytes]) -> None:
    async with output:
        try:
            async for event in iterate_in_threadpool(events):
                await output.send(_encode(event))
        finally:
            with anyio.CancelScope(shield=True):
                await run_in_threadpool(events.close)


class ChatEventResponse(StreamingResponse):
    heartbeat = 15.0

    def __init__(self, content: Generator[ServerSentEvent], status_code: int = 200, background=None):
        self.events = content
        self.output, self.frames = anyio.create_memory_object_stream[bytes](1)
        super().__init__(self.frames, status_code, media_type="text/event-stream", background=background)
        self.headers["Cache-Control"] = "no-cache"
        self.headers["X-Accel-Buffering"] = "no"

    async def _forward(self, source: MemoryObjectReceiveStream[bytes]) -> None:
        async with self.output:
            while True:
                try:
                    with anyio.move_on_after(self.heartbeat) as timeout:
                        frame = await source.receive()
                except anyio.EndOfStream:
                    return
                await self.output.send(KEEPALIVE_COMMENT if timeout.cancelled_caught else frame)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        writer, reader = anyio.create_memory_object_stream[bytes](1)
        # A blocked send must be cancelled and joined before either receiver closes.
        async with reader, self.frames, anyio.create_task_group() as tasks:
            tasks.start_soon(_producer, self.events, writer)
            tasks.start_soon(self._forward, reader)
            try:
                await super().__call__(scope, receive, send)
            finally:
                tasks.cancel_scope.cancel()
