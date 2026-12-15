"""普通问答和查询改写。只有项目默认连接复用进程级客户端。"""

from __future__ import annotations

import logging
import os
import time
from collections.abc import Iterator

from langsmith.wrappers import wrap_openai
from openai import OpenAI
from openai.types.chat import ChatCompletionChunk, ChatCompletionMessageParam
from openai.types.chat.chat_completion_chunk import ChoiceDelta

import metrics
from answer_contract import OutputLimitError
from model_transport import RequestModel, project_http

logger = logging.getLogger(__name__)

_client: OpenAI | None = None


def _get_client() -> OpenAI:
    """进程内复用一个客户端。缺密钥立刻失败。

    wrap_openai：/ask 走原生 OpenAI SDK 时也能进 LangSmith（需 LANGSMITH_TRACING=true）。
    """
    global _client
    if _client is not None:
        return _client
    api_key = os.environ.get("DEEPSEEK_API_KEY")
    base_url = os.environ.get("DEEPSEEK_BASE_URL")
    if not api_key:
        raise RuntimeError("缺少环境变量 DEEPSEEK_API_KEY，请检查项目根目录 .env")
    if not base_url:
        raise RuntimeError("缺少环境变量 DEEPSEEK_BASE_URL，请检查项目根目录 .env")
    _client = wrap_openai(
        OpenAI(
            api_key=api_key,
            base_url=base_url,
            max_retries=3,
            http_client=project_http(),
        )
    )
    return _client


def chat_once(
    user: str, system: str, *, model: str | None = None, connection: RequestModel | None = None
) -> str:
    """非流式短调用（Query Rewrite 等）。默认关深度思考，降低延迟与费用。"""
    use_model = connection.name if connection else (model or os.environ.get("FINRAG_MODEL") or "").strip()
    if not use_model:
        raise RuntimeError("缺少环境变量 FINRAG_MODEL，请检查项目根目录 .env")
    client = connection.client if connection else _get_client()
    started = time.perf_counter()
    with metrics.ModelCall("rewrite", "custom" if connection else use_model) as call:
        response = client.chat.completions.create(
            model=use_model,
            messages=[
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            stream=False,
            extra_body=None if connection else {"thinking": {"type": "disabled"}},
        )
        call.observe(response)
        elapsed = time.perf_counter() - started
        text = ""
        if response.choices:
            text = (response.choices[0].message.content or "").strip()
        logger.info("chat_once 耗时 %.3f 秒 chars=%s", elapsed, len(text))
    return text


def delta_text(delta: ChoiceDelta) -> tuple[str, str]:
    """正文来自 SDK 的 content，思考是部分服务提供的字符串扩展。"""
    content = delta.content
    if content is not None and not isinstance(content, str):
        raise TypeError("流式响应的 content 必须是字符串或 null")
    reasoning = getattr(delta, "reasoning_content", None)
    return (reasoning if isinstance(reasoning, str) else ""), content or ""


def chat(
    user: str,
    system: str,
    *,
    connection: RequestModel | None = None,
    history: list[ChatCompletionMessageParam] | None = None,
) -> Iterator[ChatCompletionChunk]:
    """厂商特定参数仅沿用在项目默认连接上。"""
    model = connection.name if connection else os.environ.get("FINRAG_MODEL")
    if not model:
        raise RuntimeError("缺少环境变量 FINRAG_MODEL，请检查项目根目录 .env")
    client = connection.client if connection else _get_client()
    options = {} if connection else {
        "stream_options": {"include_usage": True},
        "reasoning_effort": "high",
        "extra_body": {"thinking": {"type": "enabled"}},
    }

    def chunks() -> Iterator[ChatCompletionChunk]:
        logger.info("开始调用模型")
        started = time.perf_counter()
        with metrics.ModelCall("generation", "custom" if connection else model) as call:
            try:
                response = client.chat.completions.create(
                    model=model,
                    messages=[
                        {"role": "system", "content": system},
                        *(history or ()),
                        {"role": "user", "content": user},
                    ],
                    stream=True,
                    **options,
                )
            except Exception:
                logger.warning("调用失败")
                raise

            limited = False
            with response:
                # 直接消费 SDK 流，避免追踪包装器另建迭代器，在异常退出时二次收尾。
                while True:
                    try:
                        chunk = next(response)
                    except StopIteration:
                        break
                    call.observe(chunk)
                    if not isinstance(chunk.choices, list):
                        raise TypeError("流式响应的 choices 必须是列表")
                    if chunk.choices:
                        choice = chunk.choices[0]
                        limited = limited or choice.finish_reason == "length"
                        think, answer = delta_text(choice.delta)
                        if call.ttft_ms is None and (think or answer):
                            call.ttft_ms = (time.perf_counter() - started) * 1000
                    yield chunk
        logger.info("耗时 %.3f 秒", time.perf_counter() - started)
        if limited:
            raise OutputLimitError

    return chunks()
