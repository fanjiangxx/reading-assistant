"""LangSmith 观测：读 env、启动日志；不自研 telemetry。

官方开关：LANGSMITH_TRACING + LANGSMITH_API_KEY（+ 可选 LANGSMITH_PROJECT）。
文档：https://docs.langchain.com/langsmith/trace-with-langchain
"""

from __future__ import annotations

import logging
import os


def langsmith_tracing_on() -> bool:
    """仅当显式打开 tracing 且有 API key 时视为可上报。"""
    flag = (os.environ.get("LANGSMITH_TRACING") or "").strip().lower()
    if flag not in ("1", "true", "yes", "on"):
        return False
    return bool((os.environ.get("LANGSMITH_API_KEY") or "").strip())


def log_langsmith_status(logger: logging.Logger | None = None) -> None:
    """启动时打一行 on/off，绝不打印 key。"""
    log = logger or logging.getLogger(__name__)
    project = (os.environ.get("LANGSMITH_PROJECT") or "").strip() or "(default)"
    if langsmith_tracing_on():
        log.info("LangSmith tracing on (project=%s)", project)
    else:
        log.info(
            "LangSmith tracing off（需 LANGSMITH_TRACING=true 且配置 LANGSMITH_API_KEY）"
        )
