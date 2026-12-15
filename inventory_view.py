"""Read-only, per-document view of one chunk inventory generation."""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType

from ingest_pdf import _SUPPORTED_SUFFIXES, Chunk

Profile = tuple[tuple, tuple]


def _entries(group, width):
    if not isinstance(group, (tuple, list)):
        raise KeyError("库存签名格式无效")
    for entry in group:
        if not isinstance(entry, (tuple, list)) or len(entry) != width:
            raise KeyError("库存签名格式无效")
        yield tuple(entry)


def _stamps(group):
    for label, size, stamp in _entries(group, 3):
        if (not isinstance(label, str) or not label.strip()
                or type(size) is not int or size < 0 or type(stamp) is not int):
            raise KeyError("库存版本格式无效")
        yield label, size, stamp


def parser_profile(code, env, layout) -> Profile:
    code_files, env_keys = layout
    parsers = tuple(_stamps(code))
    settings = tuple(_entries(env, 2))
    if tuple(k for k, *_ in parsers) != code_files or tuple(k for k, _ in settings) != env_keys:
        raise KeyError("库存解析签名不完整")
    if any(size <= 0 or stamp <= 0 for _, size, stamp in parsers):
        raise KeyError("解析器版本无效")
    if any(not isinstance(v, str) for _, v in settings):
        raise KeyError("库存设置格式无效")
    return parsers, tuple((k, v.lower() if k == "FINRAG_PDF_TABLES" else v) for k, v in settings)


def _caption_stamp(entry):
    label, size, stamp = entry
    if len(label) == 64:
        return size == stamp == 0 and bool(re.fullmatch("[a-f0-9]{64}", label))
    return bool(re.fullmatch(r"[a-f0-9]{128}(None|\(\d+, -?\d+\))", label))


def _documents(files):
    entries = iter(_stamps(files))
    names = set()
    policies = {}
    for label, size, stamp in entries:
        path = Path(label)
        if path.suffix.lower() not in _SUPPORTED_SUFFIXES or path.name in names:
            raise KeyError("文档目录损坏或重复")
        if path.suffix.lower() == ".pdf":
            companion = next(entries, None)
            if companion is None or not _caption_stamp(companion):
                raise KeyError("图注记录与文档不符")
            if size > 0 and stamp > 0 and len(companion[0]) == 64:
                policies[path.name] = companion[0]
        names.add(path.name)
    return names, MappingProxyType(policies)


def _owner(row):
    if not isinstance(row, dict) or not isinstance(row.get("doc_id"), str) or not row["doc_id"].strip():
        raise KeyError("库存归属无效")
    return row["doc_id"]


@dataclass(frozen=True, slots=True)
class BookIndex:
    profile: Profile
    books: Mapping[str, tuple[Chunk, ...]]
    plain_pdfs: Mapping[str, str]

    @classmethod
    def build(cls, signature, rows, layout):
        if not isinstance(signature, (tuple, list)) or len(signature) != 3:
            raise KeyError("库存签名缺失")
        if not isinstance(rows, list) or not rows:
            raise KeyError("库存结构不完整")
        files, code, env = signature
        profile = parser_profile(code, env, layout)
        names, policies = _documents(files)
        grouped = {}
        for row in rows:
            name = _owner(row)
            if name not in names:
                raise KeyError("库存与文档目录不符")
            grouped.setdefault(name, []).append(row)
        return cls(profile, MappingProxyType({name: tuple(items) for name, items in grouped.items()}), policies)


def target_rows(rows, name, cid):
    target = {}
    for row in rows:
        if _owner(row) != name:
            raise KeyError("切块归属已变化")
        label = row.get("id")
        if (not isinstance(label, str) or not label.strip() or label in target
                or type(row.get("page")) is not int or row["page"] < 1
                or not isinstance(row.get("text"), str) or not row["text"].strip()):
            raise KeyError("库存切块损坏或重复")
        target[label] = row
    if cid not in target:
        raise KeyError("找不到目标切块")
    return target
