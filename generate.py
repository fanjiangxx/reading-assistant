"""把检索命中拼进提示，交给模型流式生成。"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

from gateway import chat


def generate(hits: list[dict], problem: str) -> Iterator[Any]:
    """返回模型流。证据行格式为 [id p.页码] 正文。"""
    lines = []
    for hit in hits:
        lines.append(f"[{hit['id']} p.{hit['page']}] {hit['text']}")
    allowed = "、".join(f"[{hit['id']} p.{hit['page']}]" for hit in hits)
    user = f"问题：{problem}\n\n证据：\n" + "\n".join(lines)
    system = (
        "你是读书助手。你只能根据下面给出的证据回答，禁止使用证据以外的知识。"
        "每条用到的事实后面必须标注出处，格式与证据标签一致，例如 [c012 p.50]。"
        f"本轮允许使用的出处只能来自：{allowed}。"
        "若证据不足以回答问题，不要猜测；整句明确拒答，例如："
        "「根据现有知识库证据无法回答。」"
        "拒答时不要编造数字、结论或出处。"
    )
    return chat(user, system)
