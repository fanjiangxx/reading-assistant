"""P4 主动笔记：Markdown 落盘（Obsidian 友好）。

形状对齐官方「工具写长期记忆」；存储用本地文件而非空挂 Postgres（P6 再上）。
"""

from __future__ import annotations

import re
from datetime import datetime, timezone
from pathlib import Path

_ROOT = Path(__file__).resolve().parent
_NOTES_DIR = _ROOT / "data" / "notes"
_SAFE = re.compile(r"[^\w.\u4e00-\u9fff\-]+", re.UNICODE)


def notes_dir() -> Path:
    _NOTES_DIR.mkdir(parents=True, exist_ok=True)
    return _NOTES_DIR


def _slug(text: str, fallback: str = "note") -> str:
    raw = (text or "").strip() or fallback
    cleaned = _SAFE.sub("_", raw).strip("._") or fallback
    return cleaned[:80]


def _now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def _parse_frontmatter(raw: str) -> tuple[dict[str, str], str]:
    text = raw or ""
    if not text.startswith("---\n"):
        return {}, text
    end = text.find("\n---\n", 4)
    if end < 0:
        return {}, text
    meta_block = text[4:end]
    body = text[end + 5 :]
    meta: dict[str, str] = {}
    for line in meta_block.splitlines():
        if ":" not in line:
            continue
        key, val = line.split(":", 1)
        meta[key.strip()] = val.strip().strip('"').strip("'")
    return meta, body


def save_note(
    title: str,
    body: str,
    *,
    doc_id: str | None = None,
    source: str = "user",
) -> dict:
    """写入一条 Markdown 笔记；返回元数据。"""
    title_clean = (title or "").strip() or "未命名笔记"
    body_clean = (body or "").strip()
    if not body_clean:
        raise ValueError("笔记正文不能为空。")
    created = _now_iso()
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    note_id = f"{stamp}_{_slug(title_clean)}"
    doc = (doc_id or "").strip()
    front = [
        "---",
        f'title: "{title_clean.replace(chr(34), "")}"',
        f"created: {created}",
        f"source: {source}",
    ]
    if doc:
        front.append(f'doc_id: "{doc}"')
    front.append("---")
    content = "\n".join(front) + "\n\n" + body_clean + "\n"
    path = notes_dir() / f"{note_id}.md"
    path.write_text(content, encoding="utf-8")
    return {
        "id": note_id,
        "title": title_clean,
        "doc_id": doc or None,
        "source": source,
        "created": created,
        "path": str(path.relative_to(_ROOT)).replace("\\", "/"),
        "preview": body_clean[:160] + ("…" if len(body_clean) > 160 else ""),
    }


def list_notes(limit: int = 50) -> list[dict]:
    root = notes_dir()
    files = sorted(root.glob("*.md"), key=lambda p: p.stat().st_mtime, reverse=True)
    out: list[dict] = []
    for path in files[: max(1, min(int(limit), 200))]:
        raw = path.read_text(encoding="utf-8")
        meta, body = _parse_frontmatter(raw)
        note_id = path.stem
        preview = body.strip().replace("\n", " ")
        if len(preview) > 160:
            preview = preview[:160] + "…"
        out.append(
            {
                "id": note_id,
                "title": meta.get("title") or note_id,
                "doc_id": meta.get("doc_id") or None,
                "source": meta.get("source") or "user",
                "created": meta.get("created") or "",
                "path": str(path.relative_to(_ROOT)).replace("\\", "/"),
                "preview": preview,
            }
        )
    return out


def get_note(note_id: str) -> dict:
    nid = _SAFE.sub("_", (note_id or "").strip()).strip("._")
    if not nid:
        raise KeyError("缺少 note id")
    path = notes_dir() / f"{nid}.md"
    if not path.is_file():
        raise KeyError(f"没有笔记 {nid}")
    raw = path.read_text(encoding="utf-8")
    meta, body = _parse_frontmatter(raw)
    return {
        "id": nid,
        "title": meta.get("title") or nid,
        "doc_id": meta.get("doc_id") or None,
        "source": meta.get("source") or "user",
        "created": meta.get("created") or "",
        "path": str(path.relative_to(_ROOT)).replace("\\", "/"),
        "body": body.strip(),
    }
