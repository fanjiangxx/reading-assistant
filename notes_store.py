"""P4 主动笔记：Markdown 落盘（Obsidian 友好）。

形状对齐官方「工具写长期记忆」；存储用本地文件而非空挂 Postgres（P6 再上）。
"""

from __future__ import annotations

import json
import os
import re
from datetime import UTC, datetime
from io import StringIO
from os import fsync
from pathlib import Path
from stat import S_ISREG
from tempfile import NamedTemporaryFile
from typing import TextIO, TypedDict
from uuid import uuid4

from db import personal_site

_ROOT = Path(__file__).resolve().parent
_NOTES_DIR = _ROOT / "data" / "notes"
_SAFE = re.compile(r"[^\w.\u4e00-\u9fff\-]+", re.UNICODE)


def notes_dir() -> Path:
    _NOTES_DIR.mkdir(parents=True, exist_ok=True)
    return _NOTES_DIR


# Windows rename refuses existing targets. POSIX rename replaces them, so use link there.
_publish = os.rename if os.name == "nt" else os.link


def web_note_owner(user_id: int) -> int:
    """Only the authenticated account can choose a shelf. None is reserved for local scripts."""
    if type(user_id) is not int or user_id <= 0:
        raise ValueError("缺少有效的读者编号。")
    return user_id


def _directory(owner_id: int | None) -> Path:
    root = notes_dir()
    if owner_id is None or (web_note_owner(owner_id) == 1 and personal_site()):
        return root
    # Unattributed Markdown remains private to the original personal site.
    directory = root / f"reader-{owner_id}"
    directory.mkdir(exist_ok=True)
    if directory.resolve(strict=True) != root.resolve() / directory.name or directory.is_symlink():
        raise OSError("Invalid note directory.")
    return directory


def _write_pending(stream: TextIO, content: str) -> None:
    if stream.write(content) != len(content):
        raise OSError("笔记未写完整。")
    stream.flush()
    fsync(stream.fileno())


def _store_markdown(content: str, owner_id: int | None) -> Path:
    directory = _directory(owner_id)
    windows = os.name == "nt"
    with NamedTemporaryFile(
        mode="w", encoding="utf-8", newline="", dir=directory, prefix=".note-", suffix=".part", delete=not windows,
    ) as pending:
        _write_pending(pending, content)
        if windows:
            pending.close()
        for _ in range(8):
            target = directory / f"{uuid4().hex}.md"
            try:
                _publish(pending.name, target)
            except FileExistsError:
                continue
            return target
    raise FileExistsError("暂时无法分配笔记编号，请重试。")


def _now_iso() -> str:
    return datetime.now(UTC).astimezone().isoformat(timespec="seconds")


_VERSION = "note_format: 2"
_LINE_CONTROLS = re.compile(r"[\x7f-\x9f\u2028\u2029]")


def _markdown(metadata: dict[str, str], body: str) -> str:
    lines = ["---", _VERSION]
    for key, value in metadata.items():
        encoded = json.dumps(value, ensure_ascii=False)
        scalar = _LINE_CONTROLS.sub(lambda m: f"\\u{ord(m[0]):04x}", encoded)
        lines.append(f"{key}: {scalar}")
    return "\n".join([*lines, "---", "", body, ""])


def _read_v2(text: str) -> tuple[dict[str, str], str]:
    lines = StringIO(text)
    if lines.readline() != "---\n" or lines.readline() != _VERSION + "\n":
        raise ValueError
    meta = {}
    line = lines.readline()
    for key in ("title", "created", "source", "doc_id"):
        if key == "doc_id" and line == "---\n":
            break
        prefix = key + ": "
        if not line.startswith(prefix + '"'):
            raise ValueError
        value = json.loads(line[len(prefix):])
        if not value.strip() or (key in ("title", "doc_id") and value != value.strip()):
            raise ValueError
        meta[key] = value
        line = lines.readline()
    if line != "---\n" or lines.readline() != "\n":
        raise ValueError
    body = lines.read().strip()
    if not body or datetime.fromisoformat(meta["created"]).tzinfo is None or text != _markdown(meta, body):
        raise ValueError
    return meta, body


_BARE = r"""(?![\s'"])[^\r\n]+"""
_MANUAL_VALUE = rf"""(?:"[^"\r\n]*"|'(?:[^'\r\n]|'')*+'|{_BARE})"""
_MANUAL_END = re.compile(
    rf"source: (?P<source>{_MANUAL_VALUE})\n"
    rf'(?:doc_id: (?P<doc_id>{_MANUAL_VALUE})\n)?'
    r"---\n"
)
_DOC_END = '"\n---\n\n'


def _title_end(text: str, start: int) -> tuple[str, int]:
    quote = text[start]
    pos = start + 1
    while True:
        end = text.index(quote, pos)
        if quote != "'" or not text.startswith("''", end):
            break
        pos = end + 2
    if not text.startswith("\n", end + 1):
        raise ValueError
    value = text[start + 1:end]
    if quote == "'":
        value = value.replace("''", "'")
        if not value or value != value.strip():
            raise ValueError
    return value, end + 2


def _manual_tail(text: str, pos: int, meta: dict) -> tuple[dict, str]:
    match = _MANUAL_END.match(text, pos)
    if match is None:
        raise ValueError
    for key, value in match.groupdict().items():
        if value is None:
            continue
        if value.startswith("'"):
            value = value[1:-1].replace("''", "'")
        elif value.startswith('"'):
            value = value[1:-1]
        if not value.strip():
            raise ValueError
        meta[key] = value
    body = text[match.end():].strip()
    if not body:
        raise ValueError
    return meta, body


def _trimmed(text: str, start: int, end: int) -> bool:
    return start < end and not text[start].isspace() and not text[end - 1].isspace()


def _legacy_tail(text: str, pos: int, meta: dict) -> tuple[dict, str]:
    if not text.endswith("\n"):
        raise ValueError
    last = len(text) - 1
    if text.startswith("---\n\n", pos):
        if not _trimmed(text, pos + 5, last):
            raise ValueError
        return meta, text[pos + 5:last]
    prefix = 'doc_id: "'
    if not text.startswith(prefix, pos):
        raise ValueError
    start = pos + len(prefix)
    cursor = start
    cut = None
    # 两个合法闭引号必然对应不同长度的书标。唯一切口确定前只检查端点。
    while (end := text.find(_DOC_END, cursor)) >= 0:
        cursor = end + len(_DOC_END)
        if _trimmed(text, start, end) and _trimmed(text, cursor, last):
            if cut is not None:
                raise ValueError
            cut = end
    if cut is None:
        raise ValueError
    meta["doc_id"] = text[start:cut]
    return meta, text[cut + len(_DOC_END):last]


def _read_legacy(raw: str) -> tuple[dict[str, str], str]:
    text = raw
    if raw.startswith("---\r\n"):
        text = raw.replace("\r\n", "\n")
        if text.replace("\n", "\r\n") != raw:
            raise ValueError
    if not text.startswith("---\n"):
        raise ValueError
    pos = 4
    meta = {}
    quoted = text.startswith(('title: "', "title: '"), pos)
    if quoted:
        meta["title"], pos = _title_end(text, pos + len("title: "))
    elif text.startswith("title: ", pos):
        start = pos + len("title: ")
        end = text.index("\n", start)
        if not re.fullmatch(_BARE, text[start:end]):
            raise ValueError
        meta["title"] = text[start:end]
        pos = end + 1
    if not text.startswith("created: ", pos):
        return _manual_tail(text, pos, meta)
    start = pos + len("created: ")
    end = text.index("\n", start)
    created = text[start:end]
    meta["created"] = created
    if not re.fullmatch(_BARE, created):
        raise ValueError
    if not created[0].isdigit():
        return _manual_tail(text, end + 1, meta)
    when = datetime.fromisoformat(created)
    if not quoted or when.tzinfo is None or when.isoformat(timespec="seconds") != created:
        raise ValueError
    pos = end + 1
    if not text.startswith("source: ", pos):
        raise ValueError
    start = pos + len("source: ")
    end = text.index("\n", start)
    source = text[start:end]
    if not source.strip() or "\r" in source:
        raise ValueError
    meta["source"] = source
    return _legacy_tail(text, end + 1, meta)


def decode_record(path: Path, data: bytes) -> tuple[dict, str] | None:
    try:
        text = data.decode("utf-8")
        if text.startswith("---\nnote_format: 3\n"):
            from note_workspace import parse_edition

            meta, body = parse_edition(text)
        else:
            parser = _read_v2 if text.startswith("---\nnote_format:") else _read_legacy
            meta, body = parser(text)
    except (ValueError, KeyError, TypeError):
        return None
    return {
        **meta,
        "id": path.stem,
        "title": meta.get("title", path.stem),
        "doc_id": meta.get("doc_id"),
        "source": meta["source"],
        "created": meta.get("created", ""),
        "path": str(path.relative_to(_ROOT)).replace("\\", "/"),
    }, body


def _read_note(path: Path) -> tuple[dict, str] | None:
    return decode_record(path, path.read_bytes())


def save_note(
    title: str,
    body: str,
    *,
    doc_id: str | None = None,
    source: str = "user",
    owner_id: int | None = None,
) -> dict:
    """写入一条 Markdown 笔记；返回元数据。"""
    title_clean = (title or "").strip() or "未命名笔记"
    body_clean = (body or "").strip()
    if not body_clean:
        raise ValueError("笔记正文不能为空。")
    created = _now_iso()
    doc = (doc_id or "").strip()
    metadata = {"title": title_clean, "created": created, "source": source}
    if doc:
        metadata["doc_id"] = doc
    path = _store_markdown(_markdown(metadata, body_clean), owner_id)
    return {
        "id": path.stem,
        "title": title_clean,
        "doc_id": doc or None,
        "source": source,
        "created": created,
        "path": str(path.relative_to(_ROOT)).replace("\\", "/"),
        "preview": body_clean[:160] + ("…" if len(body_clean) > 160 else ""),
    }


class NoteScan(TypedDict):
    notes: list[dict]
    skipped: int
    complete: bool


def _scan_files(limit: int, owner_id: int | None) -> NoteScan:
    files = []
    for path in _directory(owner_id).iterdir():
        if path.match("*.md"):
            info = path.stat(follow_symlinks=False)
            if S_ISREG(info.st_mode):
                files.append((info.st_mtime, path))
    files.sort(key=lambda pair: pair[0], reverse=True)
    skipped = hidden = 0
    out = []
    for _, path in files:
        record = _read_note(path)
        if record is None:
            skipped += 1
            continue
        note, body = record
        if note.get("trashed"):
            hidden += 1
            continue
        preview = re.sub(r"\r\n?|\n", " ", body)
        note["preview"] = preview[:160] + ("…" if len(preview) > 160 else "")
        out.append(note)
        if len(out) == limit:
            break
    return {"notes": out, "skipped": skipped, "complete": len(out) + skipped + hidden == len(files)}


def scan_notes(limit: int = 50, *, owner_id: int | None = None) -> NoteScan:
    """按新到旧扫描。未扫尽时，skipped 只计已读范围；I/O 失败不返回部分结果。"""
    count = max(1, min(int(limit), 200))
    try:
        return _scan_files(count, owner_id)
    except OSError as exc:
        error = PermissionError if isinstance(exc, PermissionError) else OSError
    raise error("Note storage is not readable.")


def list_notes(limit: int = 50, *, owner_id: int | None = None) -> list[dict]:
    return scan_notes(limit, owner_id=owner_id)["notes"]


def get_note(note_id: str, *, owner_id: int | None = None) -> dict:
    nid = _SAFE.sub("_", (note_id or "").strip()).lstrip("._")
    if not nid:
        raise KeyError("缺少 note id")
    path = _directory(owner_id) / f"{nid}.md"
    try:
        record = _read_note(path) if S_ISREG(path.stat(follow_symlinks=False).st_mode) else None
    except FileNotFoundError:
        record = None
    if record is None or record[0].get("trashed"):
        raise KeyError(f"没有笔记 {nid}")
    note, body = record
    return {**note, "body": body}
