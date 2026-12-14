"""不许把"某一本具体的书"写进产品代码与提示词。

背景（2026-12-10）：Tutor 的系统提示里曾经写着一串《精力管理》的章节词
（情感精力 / 仪式习惯 / 威胁→挑战），`ingest_pdf` 也内置过默认年报路径。
后果是：用户导入别的书时，模型顺着提示猜书名、把答案说成另一本书。
根因不是"提示写得不够好"，而是**把演示数据当成了产品常量**。

这条规则用测试钉住：产品代码里出现书名/文件名类字面量就红。
"""

from __future__ import annotations

import os
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

# 只扫产品代码；eval / tests / 文档 / 数据目录不在此列（它们本来就该有具体书）。
EXCLUDED_DIRS = {
    ".agents", ".git", ".idea", ".pytest_cache", ".references", ".venv", "__pycache__",
    "chroma_db", "data", "eval", "loadtest", "node_modules", "runs", "tests",
}

# 文件名形态：xxx.pdf / xxx.epub / xxx.docx / xxx.pptx
FILE_LITERAL = re.compile(r"[\w\u4e00-\u9fff《》\-\.]{1,60}\.(?:pdf|epub|docx|pptx)\b", re.I)


def _product_files() -> list[Path]:
    files: list[Path] = []
    for directory, dirs, names in os.walk(ROOT):
        dirs[:] = sorted(set(dirs) - EXCLUDED_DIRS)
        for name in sorted(names):
            path = Path(directory) / name
            if path.suffix in {".py", ".html", ".js"}:
                files.append(path)
    return files


def test_no_book_filename_literals_in_product_code():
    offenders: list[str] = []
    for path in _product_files():
        text = path.read_text(encoding="utf-8")
        for line_no, line in enumerate(text.splitlines(), 1):
            stripped = line.strip()
            if stripped.startswith("#") or stripped.startswith("//"):
                continue
            for match in FILE_LITERAL.finditer(line):
                token = match.group(0)
                # 只允许"后缀常量"写法：".pdf" / ".epub" 这种
                if token.startswith("."):
                    continue
                offenders.append(f"{path.name}:{line_no} {token}")
    assert not offenders, "产品代码里不许出现具体文件名：\n" + "\n".join(offenders)


def test_prompt_has_no_specific_book_vocabulary():
    """提示词里不许出现某一本书的专有章节词（换一本书就变成偏见）。"""
    banned = ("精力管理", "情感精力", "仪式习惯", "无职转生", "美的年报", "如何阅读一本书", "家用电器行业", "合康新能", "_ROW_GOLD_YOY", "特典小册子")
    offenders: list[str] = []
    for path in _product_files():
        text = path.read_text(encoding="utf-8")
        for match in re.finditer(r"\bq\d{3}\b", text, re.IGNORECASE):
            offenders.append(f"{path.name}: {match.group()}")
        for word in banned:
            if word in text:
                offenders.append(f"{path.name}: {word}")
    assert not offenders, "产品代码/提示里不许写具体书名或专有词：\n" + "\n".join(offenders)