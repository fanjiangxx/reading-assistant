"""FinRAG MCP Server：把书库检索暴露给 Cursor / 外部 Agent。

官方主路径：MCP Python SDK · FastMCP（默认 stdio，供 Cursor 拉起子进程）
https://py.sdk.modelcontextprotocol.io/v1/
对照仓内 [[04-MCP与Gateway]]：search_filings → 带 page 的 snippet；
只读管理员明确列出的公开文件，不调用生成模型或网页私有索引。
"""

from __future__ import annotations

import os
from pathlib import Path

from project_env import startup_environment

_ROOT = Path(__file__).resolve().parent
with startup_environment(__name__, override=True):
    from mcp.server.fastmcp import FastMCP

    # Initialize native parsers and NumPy before the Windows stdio reader starts.
    from bm25_store import rank_local
    from ingest_pdf import ingest_docx, ingest_path, ingest_pdf, ingest_pptx

mcp = FastMCP(
    "finrag-search",
    instructions=(
        "Search explicitly published local documents only. "
        "Use search_filings for retrieval with page snippets; do not expect generation here."
    ),
)


def _format_hits(hits: list[dict]) -> str:
    if not hits:
        return "检索无命中。请换问法或检查 doc_id 是否与书库文件名一致。"
    lines: list[str] = []
    for i, h in enumerate(hits, 1):
        text = (h.get("text") or "").replace("\n", " ").strip()
        if len(text) > 400:
            text = text[:400] + "…"
        lines.append(
            f"{i}. id={h.get('id')} doc_id={h.get('doc_id')} page={h.get('page')}\n"
            f"   {text}"
        )
    return "\n".join(lines)


def _published():
    root = _ROOT / "data"
    names = {name.strip() for name in os.getenv("FINRAG_MCP_PUBLIC_DOCS", "").split(",")}
    if not root.is_dir() or root.is_symlink() or root.resolve() != _ROOT.resolve() / "data":
        return {}
    suffixes = {".md", ".markdown", ".txt", ".pdf", ".epub", ".docx", ".pptx"}
    return {p.name: p for p in sorted(root.iterdir())
            if p.name in names and p.suffix.lower() in suffixes and not p.is_symlink()
            and p.is_file() and p.stat().st_nlink == 1}


def _public_chunks(path):
    # Parse Office text directly. Never consult shared previews or generated captions.
    if path.suffix.lower() == ".pdf":
        return ingest_pdf(path, captions=False, enhance=False)
    parser = {".docx": ingest_docx, ".pptx": ingest_pptx}.get(path.suffix.lower())
    return parser(path) if parser else ingest_path(path, enhance=False)


@mcp.tool()
def search_filings(query: str, doc_id: str = "", top_k: int = 5) -> str:
    """在本地公开资料中检索原文片段（含页码）。不调用大模型生成回答。

    Args:
        query: 检索问句或关键词。
        doc_id: 可选；非空则只搜该书（以 list_docs 为准）。
        top_k: 返回条数，默认 5，最大 20。
    """
    q = (query or "").strip()
    if not q:
        return "query 不能为空。"
    try:
        k = int(top_k)
    except (TypeError, ValueError):
        k = 5
    k = max(1, min(k, 20))
    scope = (doc_id or "").strip() or None
    files = _published()
    if scope and scope not in files:
        return "公开资料中没有这本书。"
    selected = [files[scope]] if scope else files.values()
    rows = [row for path in selected for row in _public_chunks(path)]
    return _format_hits(rank_local(rows, q, k))


@mcp.tool()
def list_docs() -> str:
    """列出明确授权给外部工具的公开文件名。"""
    names = _published()
    if not names:
        return "没有公开资料。请在本机配置 FINRAG_MCP_PUBLIC_DOCS。"
    return "可检索公开资料：\n" + "\n".join(f"- {name}" for name in names)


def main() -> None:
    # 默认 stdio：Cursor / mcp Inspector 以子进程方式连接
    mcp.run()


if __name__ == "__main__":
    main()
