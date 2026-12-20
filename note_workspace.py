"""Authenticated Markdown notebook. The current file is the sole commit point."""

from __future__ import annotations

import hashlib
import json
import os
import re
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from stat import S_ISREG
from tempfile import NamedTemporaryFile
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

import notes_store as store

Short = Annotated[str, Field(max_length=256)]
Digest = Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]


class Origin(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    doc: Short
    session: Short = ""
    turn: Short = ""
    label: Short = ""
    page: int = Field(default=0, ge=0)
    edition: Short = ""


class Anchor(BaseModel):
    """A bound label in Markdown. Positions are Unicode code points."""
    model_config = ConfigDict(extra="forbid", strict=True)
    at: int = Field(ge=0, le=1_000_000)
    label: str = Field(min_length=1, max_length=512)
    doc: Short
    page: int = Field(gt=0)
    edition: Digest | None = None
    chunk: Short
    digest: Digest


class Mutation(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    reader: int = Field(gt=0)
    op_id: str = Field(pattern=r"^[0-9a-f]{32}$")
    action: Literal["create", "edit", "append", "trash", "recover", "restore"]
    base: Digest | None = None
    target: Digest | None = None
    title: Short = ""
    body: str = Field(default="", max_length=1_000_000)
    tags: list[Annotated[str, Field(max_length=40)]] = Field(default_factory=list, max_length=24)
    pinned: bool = False
    doc_id: Short | None = None
    origins: list[Origin] = Field(default_factory=list, max_length=80)
    anchors: list[Anchor] = Field(default_factory=list, max_length=1024)
    source: Literal["user"] = "user"


class Conflict(Exception):
    """Another revision was published before this write."""


class Header(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    title: str
    created: str
    source: str
    doc_id: str | None
    updated: str
    tags: list[str]
    pinned: bool
    trashed: bool
    origins: list[Origin]
    anchors: list[Anchor] = Field(default_factory=list, max_length=1024)
    parent: Digest | None
    op_id: str
    receipt: Digest


def parse_edition(raw):
    header, sep, body = raw[len("---\nnote_format: 3\n"):].partition("\n---\n\n")
    if not sep or not body.strip() or not body.endswith("\n"):
        raise ValueError
    lines = header.split("\n")
    values = {k: json.loads(v) for k, v in (line.split(": ", 1) for line in lines)}
    if len(values) != len(lines):
        raise ValueError
    return Header.model_validate(values).model_dump(), body[:-1]


def _encode(note):
    keys = Header.model_fields
    header = Header.model_validate({key: note[key] for key in keys}).model_dump()
    lines = ["---", "note_format: 3"]
    for key, value in header.items():
        encoded = json.dumps(value, ensure_ascii=False, separators=(", ", ": "))
        encoded = re.sub(r"[\x7f-\x9f\u2028\u2029]", lambda m: f"\\u{ord(m[0]):04x}", encoded)
        lines.append(f"{key}: {encoded}")
    return "\n".join([*lines, "---", "", note["body"], ""]).encode()


def _digest(data):
    return hashlib.sha256(data).hexdigest()


def _path(root, nid):
    if not nid or store._SAFE.search(nid) or nid.startswith((".", "_")) or len(nid) > 250:
        raise KeyError
    return root / (nid + ".md")


def _archive(path):
    base = path.parent / (".revisions-" + _digest(path.stem.encode()))
    if base.is_symlink() or base.resolve() != path.parent.resolve() / base.name:
        raise OSError
    return base


def _read(path, version=None):
    src = path if not version else _archive(path) / (version + ".md")
    if version and not re.fullmatch("[0-9a-f]{64}", version):
        raise KeyError
    try:
        if not S_ISREG(src.stat(follow_symlinks=False).st_mode):
            raise KeyError
        raw = src.read_bytes()
    except FileNotFoundError:
        raise KeyError from None
    record = store.decode_record(path, raw)
    stamp = _digest(raw)
    if not record or (version and version != stamp):
        raise KeyError
    info, body = record
    return {"anchors": [], "pinned": False, "tags": [], "trashed": False, "origins": [], "updated": info["created"],
            **info, "version": stamp, "body": body}, raw


def summary(note):
    row = {k: note[k] for k in ("id", "title", "doc_id", "created", "updated", "tags",
                                "pinned", "trashed", "version")}
    row["preview"] = " ".join(note["body"][:160].split())
    return row


def browse(owner, q="", tag="", book="", trash=False, sort="updated", offset=0):
    rows, tags, books = [], set(), set()
    skipped = 0
    terms = q.casefold().split()
    for path in store._directory(owner).glob("*.md"):
        try:
            note, _ = _read(_path(path.parent, path.stem))
        except KeyError:
            skipped += 1
            continue
        if note["trashed"] != trash:
            continue
        tags.update(note["tags"])
        linked = {value["doc"] for value in [*note["origins"], *note["anchors"]] if value["doc"]}
        if note["doc_id"]:
            linked.add(note["doc_id"])
        books.update(linked)
        if (tag and tag not in note["tags"]) or (book and book not in linked):
            continue
        if terms:
            text = "\n".join([note["title"], note["doc_id"] or "", *note["tags"], note["body"]]).casefold()
            if any(t not in text for t in terms):
                continue
        rows.append(summary(note))
    if sort not in ("title", "created", "updated"):
        raise ValueError
    rows.sort(key=lambda r: (r[sort].casefold(), r["id"]), reverse=sort != "title")
    rows.sort(key=lambda r: not r["pinned"])
    return dict(notes=rows[offset:offset+50], total=len(rows), skipped=skipped, tags=sorted(tags), books=sorted(books))


def detail(owner, nid, version, history, offset=0):
    path = _path(store._directory(owner), nid)
    current, _ = _read(path)
    if version and version != current["version"]:
        item, _ = _read(path, version)
        return dict(note=item)
    result = dict(note=current)
    if history:
        rows, seen = [], set()
        cursor = current.get("parent")
        while cursor and len(rows) < offset + 50:
            if cursor in seen:
                raise OSError
            seen.add(cursor)
            item, _ = _read(path, cursor)
            rows.append(summary(item))
            cursor = item.get("parent")
        result.update(history=rows[offset:], more=bool(cursor))
    return result


@contextmanager
def _lock(root):
    lock = root / ".notebook.lock"
    if lock.is_symlink():
        raise OSError
    with lock.open("a+b") as stream:
        stream.seek(0)
        if os.name == "nt":
            import msvcrt

            msvcrt.locking(stream.fileno(), msvcrt.LK_LOCK, 1)
        else:
            import fcntl

            fcntl.flock(stream, fcntl.LOCK_EX)
        yield


def _publish(path, data, *, replace=False):
    if path.is_symlink():
        raise OSError
    with NamedTemporaryFile(dir=path.parent, prefix=".writing-", suffix=".part", delete=False) as tmp:
        try:
            tmp.write(data)
            tmp.flush()
            os.fsync(tmp.fileno())
            tmp.close()
            if replace:
                os.replace(tmp.name, path)
            else:
                store._publish(tmp.name, path)
        finally:
            tmp.close()
            Path(tmp.name).unlink(missing_ok=True)


def _relocate(old, content):
    """Preserve labels on untouched sides of edits. Never infer links from new text."""
    before = old["body"]
    if not old["anchors"] or content == before:
        return old["anchors"]
    limit = min(len(before), len(content))
    left = 0
    while left < limit and before[left] == content[left]:
        left += 1
    right = 0
    while right < limit - left and before[-right-1] == content[-right-1]:
        right += 1
    kept = []
    for a in old["anchors"]:
        start, label = a["at"], a["label"]
        if start + len(label) <= left:
            kept.append(a)
        elif start >= len(before) - right:
            kept.append({**a, "at": start + len(content) - len(before)})
        else:
            context = before[max(0, start - 24):start + len(label) + 24]
            pos = content.find(context)
            if pos >= 0 and content.find(context, pos + 1) == -1 and before.count(context) == 1:
                kept.append({**a, "at": pos + min(start, 24)})
    return sorted(kept, key=lambda item: item["at"])


def _anchors(old, note, op):
    if op.action == "edit":
        links = _relocate(old, note["body"])
    else:
        links = list(old["anchors"]) if old else []
        offset = len(old["body"]) + 2 if old else 0
        links.extend({**a.model_dump(), "at": a.at + offset} for a in op.anchors)
    cursor = 0
    for link in links:
        start, label = link["at"], link["label"]
        if start < cursor or not note["body"].startswith(label, start):
            raise ValueError
        cursor = start + len(label)
    if len(links) > 1024:
        raise ValueError
    return links


def _apply(path, old, op):
    now = datetime.now(UTC).isoformat(timespec="microseconds")
    if not old:
        note = dict(created=now, doc_id=op.doc_id or None, source="user", origins=[], trashed=False)
    else:
        note = old.copy()
        if old["trashed"] != (op.action == "recover"):
            raise Conflict
    if op.action in ("create", "edit"):
        tags = [t.strip().lstrip("#") for t in op.tags]
        note.update(title=op.title.strip() or "未命名笔记", body=op.body.strip(),
                    tags=list(dict.fromkeys(t for t in tags if t)), pinned=op.pinned)
    elif op.action == "append":
        if not op.body.strip():
            raise ValueError
        note["body"] += "\n\n" + op.body.strip()
    elif op.action in ("trash", "recover"):
        note["trashed"] = op.action == "trash"
    elif op.action == "restore" and op.target:
        previous, _ = _read(path, op.target)
        note = {**previous, "trashed": False}
    else:
        raise ValueError
    if op.action in ("create", "edit", "append"):
        note["anchors"] = _anchors(old, note, op)
    if op.action in ("create", "append"):
        for origin in op.origins:
            value = origin.model_dump()
            if value not in note["origins"]:
                note["origins"].append(value)
    if not note["body"] or len(note["body"]) > 1_000_000 or len(note["origins"]) > 256:
        raise ValueError
    note.update(updated=now, parent=op.base, op_id=op.op_id, id=path.stem)
    return note


def commit(owner, nid, op):
    if owner != op.reader or (op.action == "create") != (nid is None and op.base is None):
        raise ValueError
    if op.action != "create" and (not nid or not op.base):
        raise ValueError
    root = store._directory(owner)
    path = _path(root, nid or op.op_id)
    receipt = _digest(op.model_dump_json(exclude=None if op.anchors else {"anchors"}).encode())
    with _lock(root):
        old = None
        if nid or path.exists():
            old, raw = _read(path)
            if old.get("op_id") == op.op_id:
                if old.get("receipt") != receipt:
                    raise Conflict
                return summary(old)
            if old["version"] != op.base:
                raise Conflict
        note = _apply(path, old, op)
        note["receipt"] = receipt
        data = _encode(note)
        if old:
            archive = _archive(path)
            archive.mkdir(exist_ok=True)
            backup = archive / (old["version"] + ".md")
            if not backup.exists():
                _publish(backup, raw)
            if backup.is_symlink() or backup.read_bytes() != raw or _read(path)[1] != raw:
                raise Conflict
        _publish(path, data, replace=bool(old))
        note["version"] = _digest(data)
        return summary(note)
