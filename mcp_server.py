"""FinRAG MCP Server：把书库检索暴露给 Cursor / 外部 Agent。

官方主路径：MCP Python SDK · FastMCP（默认 stdio，供 Cursor 拉起子进程）
https://py.sdk.modelcontextprotocol.io/v1/
对照仓内 [[04-MCP与Gateway]]：search_filings → 带 page 的 snippet；
**不在 MCP 里调生成模型**，检索一律走 retrieve。
"""

from __future__ import annotations

from pathlib import Path

from project_env import startup_environment

_ROOT = Path(__file__).resolve().parent
with startup_environment(__name__, override=True):
    from mcp.server.fastmcp import FastMCP

mcp = FastMCP(
    "finrag-search",
    instructions=(
        "Search local indexed books/filings (FinRAG). "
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


@mcp.tool()
def search_filings(query: str, doc_id: str = "", top_k: int = 5) -> str:
    """在已索引书库中检索原文片段（含页码）。不调用大模型生成回答。

    Args:
        query: 检索问句或关键词。
        doc_id: 可选；非空则只搜该书（与侧栏书名 / 文件名一致）。
        top_k: 返回条数，默认 5，最大 20。
    """
    from retrieve import retrieve

    q = (query or "").strip()
    if not q:
        return "query 不能为空。"
    try:
        k = int(top_k)
    except (TypeError, ValueError):
        k = 5
    k = max(1, min(k, 20))
    scope = (doc_id or "").strip() or None
    hits = retrieve(q, k=k, doc_id=scope)
    return _format_hits(hits)


@mcp.tool()
def list_docs() -> str:
    """列出 data/（含 uploads）下已支持的文档 id（可供 search_filings 的 doc_id）。

    不含 data/notes（笔记目录，不是书库）。
    """
    from ingest_pdf import list_data_files

    paths = list_data_files(_ROOT / "data")
    if not paths:
        return "书库为空。请先往 data/ 或网页导入 PDF/TXT/MD/EPUB。"
    lines = [f"- {p.name}" for p in paths]
    return "已索引/可检索文档（doc_id = 文件名）：\n" + "\n".join(lines)


def main() -> None:
    # 默认 stdio：Cursor / mcp Inspector 以子进程方式连接
    mcp.run()


if __name__ == "__main__":
    main()
