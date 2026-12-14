"""多轮指代 → 独立检索问句（Query Rewrite / query enhancement）。

对照官方：两步 RAG 在检索前改写含糊/指代问句
https://docs.langchain.com/oss/python/langchain/retrieval-optimization#transform-the-query
形状对齐 Agentic RAG 的 rewrite 节点（单次 LLM，不引入重试环）。
"""

from __future__ import annotations

import logging
import os
import re
from typing import TYPE_CHECKING

from session_store import last_user_question

if TYPE_CHECKING:
    from model_transport import RequestModel

logger = logging.getLogger(__name__)

_REWRITE_SYSTEM = """你是检索查询改写器。根据「上一轮用户问」把「本轮追问」改写成一句独立、可直接用于书库检索的问句。
规则：
1. 补全指代（它/该/那/this/that/营收呢/利润呢等），保留主体与度量。
2. 输出语种必须与「本轮用户问」一致（中文追问→中文；英文追问→英文），不要强行翻译成另一种语言。
3. 只输出改写后的问句本身，不要解释、不要引号、不要前缀。
4. 不要编造上一轮未出现的公司名、书名或数字。
5. 若本轮已是完整问句，可轻微润色，不要无故加长。"""


def rewrite_enabled() -> bool:
    """FINRAG_QUERY_REWRITE 默认开；0/false/off/no 关闭。"""
    raw = (os.environ.get("FINRAG_QUERY_REWRITE") or "1").strip().lower()
    return raw not in ("0", "false", "no", "off")


def concat_fallback(
    problem: str,
    history: list[dict] | None,
    passage: str | None = None,
) -> str:
    """旧行为：上轮用户问 + 本问（可选框选前缀）字符串拼接。"""
    prev = last_user_question(history or [])
    parts: list[str] = []
    focus = (passage or "").strip()
    if focus:
        parts.append(focus[:400])
    if prev:
        parts.append(prev)
    parts.append(problem)
    return " ".join(parts)


def _clean_rewritten(text: str) -> str:
    t = (text or "").strip()
    t = t.strip("「」\"'")
    t = re.sub(r"^(改写后的问句|改写|问句)\s*[:：]\s*", "", t)
    return t.strip()


def rewrite_for_retrieve(
    problem: str,
    history: list[dict] | None = None,
    passage: str | None = None,
    connection: RequestModel | None = None,
) -> tuple[str, str]:
    """返回 (retrieve_query, method)。

    method: plain | concat | rewrite
    - 无上轮：plain（本问；有框选仍拼前缀）
    - 关开关或改写失败：concat
    - 成功 LLM 改写：rewrite（框选仍作前缀拼在改写句前）
    """
    text = (problem or "").strip()
    focus = (passage or "").strip()
    prev = last_user_question(history or [])

    if not prev:
        q = concat_fallback(text, None, passage=focus) if focus else text
        return q, "plain"

    if not rewrite_enabled():
        return concat_fallback(text, history, passage=focus), "concat"

    user = (
        f"上一轮用户问：{prev}\n"
        f"本轮追问：{text}\n"
        "请输出一句完整检索问句："
    )
    try:
        from gateway import chat_once

        rewritten = _clean_rewritten(chat_once(user, _REWRITE_SYSTEM, connection=connection))
        if not rewritten or rewritten == text:
            # 空或未改：回退拼接，避免无意义多一次
            if not rewritten:
                logger.warning("query rewrite 空结果，回退 concat")
                return concat_fallback(text, history, passage=focus), "concat"
        parts: list[str] = []
        if focus:
            parts.append(focus[:400])
        parts.append(rewritten)
        return " ".join(parts), "rewrite"
    except Exception:
        logger.warning("query rewrite 失败，回退 concat")
        return concat_fallback(text, history, passage=focus), "concat"
