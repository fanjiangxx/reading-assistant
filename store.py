"""切块名单。import 时不读文件；第一次 load_chunks() 才解析 data/ 下支持的格式。"""

from __future__ import annotations

import json
import logging
import os
from dataclasses import dataclass
from pathlib import Path
from threading import RLock
from typing import TYPE_CHECKING

from active_corpus import binding as current_corpus
from ingest_pdf import Chunk, _pdf_tables_enabled, ingest_path, list_data_files
from page_coordinates import checked_origin, checked_position
from source_identity import digest
from vlm_caption import _policy as caption_policy
from vlm_caption import caption_version

if TYPE_CHECKING:
    from inventory_view import BookIndex

logger = logging.getLogger(__name__)

_ROOT = Path(__file__).resolve().parent
_DATA_DIR = _ROOT / "data"
_CACHE_FILE = _DATA_DIR / "previews" / "chunks_cache.json"
_CODE_FILES = (
    "ingest_pdf.py",
    "ocr.py",
    "vlm_caption.py",
    "office_struct.py",
    "pdf_preview.py",
    "store.py",
)

_chunks: list[Chunk] | None = None
# data/ 文件集合（路径+大小+修改时间）签名：worker 在另一个进程里导入新书，
# API 进程的缓存必须能自己发现“库变了”，否则新书只有 /book/text 能看到、检索查不到。
_sig: tuple | None = None

# 这些开关会改变切块文本，必须进签名；否则改了 CHUNK_SIZE / 打开 OCR、VLM、
# PDF 表格后，重启仍从 chunks_cache.json 读到旧块，调参与消融都会静默失效。
_ENV_KEYS = (
    "FINRAG_CHUNK_MODE",
    "FINRAG_CHUNK_SIZE",
    "FINRAG_CHUNK_OVERLAP",
    "FINRAG_PDF_TABLES",
    "FINRAG_OCR",
    "FINRAG_VLM_CAPTION",
    "FINRAG_VLM_MAX_PAGES",
    "FINRAG_VLM_MODEL",
    "FINRAG_OFFICE_STRUCT",
)


def _data_signature() -> tuple:
    try:
        files = list_data_files()
    except Exception:  # noqa: BLE001
        return ()
    sig: list[tuple[str, int, int]] = []
    for path in files:
        try:
            st = path.stat()
        except OSError:
            continue
        sig.append((str(path), int(st.st_size), int(st.st_mtime_ns)))
        if path.suffix.lower() == ".pdf":
            sig.append(caption_version(path))
    return tuple(sig)


def _code_signature() -> tuple:
    """解析器代码变了，旧的落盘缓存也不能再用（避免改了 parser 还读旧块）。"""
    sig: list[tuple[str, int, int]] = []
    for name in _CODE_FILES:
        path = _ROOT / name
        try:
            st = path.stat()
        except OSError:
            continue
        sig.append((name, int(st.st_size), int(st.st_mtime_ns)))
    return tuple(sig)


def _env_signature() -> tuple:
    """影响切块文本的开关值；改了就让落盘缓存失效。"""
    return tuple((name, (os.environ.get(name) or "").strip()) for name in _ENV_KEYS)


def _signature() -> tuple:
    return (_data_signature(), _code_signature(), _env_signature())


def _sig_json(sig: tuple) -> list:
    return [[list(x) for x in part] for part in sig]


def _read_disk(sig_json: list) -> list[Chunk] | None:
    if not _CACHE_FILE.is_file():
        return None
    try:
        data = json.loads(_CACHE_FILE.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return None
    if data.get("sig") != sig_json:
        return None
    chunks = data.get("chunks")
    if not isinstance(chunks, list) or not chunks:
        return None
    return chunks


@dataclass(frozen=True, slots=True)
class _Resident:
    signature: tuple | None
    rows: list[Chunk] | None
    index: BookIndex | None


_lock = RLock()
_published: _Resident | None = None


def _layout():
    return _CODE_FILES, _ENV_KEYS


def _capture(sig, rows):
    from inventory_view import BookIndex

    if rows is None and sig is None:
        return None
    try:
        index = BookIndex.build(sig, rows, _layout())
    except KeyError:
        index = None
    return _Resident(sig, rows, index)


def _publish(sig, rows):
    global _chunks, _sig, _published
    snapshot = _capture(sig, rows)
    with _lock:
        _sig, _chunks, _published = sig, rows, snapshot
    return rows


def resident_chunks() -> _Resident | None:
    global _published
    with _lock:
        if _published is None or _published.rows is not _chunks or _published.signature is not _sig:
            _published = _capture(_sig, _chunks)
        return _published


def _disk_inventory():
    try:
        _CACHE_FILE.stat()
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise KeyError("无法检查库存") from exc
    try:
        data = json.loads(_CACHE_FILE.read_text(encoding="utf-8"))
        return data["sig"], data["chunks"]
    except (OSError, ValueError, TypeError, KeyError) as exc:
        raise KeyError("库存不可读") from exc


def _pdf_versions(rows):
    versions = {}
    for row in rows:
        position = checked_position(row)
        origin = checked_origin(row)
        if ("page_span" in row) != bool(position) or ("page_origin" in row) != bool(origin):
            raise KeyError("库存页记录已损坏")
        if position and origin:
            raise KeyError("库存页标记冲突")
        version = position.version if position else origin["version"] if origin else None
        if versions.setdefault(row["page"], version) != version:
            raise KeyError("库存页版本冲突")
    return versions


def _retired(target, cid, current_page, historical):
    versions = _pdf_versions(target.values())
    if historical and not all(versions.values()):
        raise KeyError("旧库存缺少页版本")
    if not all(versions.values()) or (not historical and _pdf_tables_enabled()):
        return False
    changed = set()
    for page, version in versions.items():
        text = current_page(page)
        if not text or not text.strip():
            raise KeyError("资料页无法核对")
        if digest(text) != version:
            changed.add(page)
    if changed and (historical or target[cid]["page"] not in changed):
        raise KeyError("切块位置与当前书页不一致")
    return bool(changed)


def book_inventory(resident, name: str, cid: str, current_page, resolve, replay):
    """A prior parser can prove an exact location, never authorize native fallback."""
    from inventory_view import BookIndex, parser_profile, target_rows

    if isinstance(resident, list):
        target = target_rows((r for r in resident if isinstance(r, dict) and r.get("doc_id") == name), name, cid)
        return resolve(target[cid])

    active = parser_profile(_code_signature(), _env_signature(), _layout())

    def lookup(index):
        if index is None:
            raise KeyError("库存来源不明")
        code, settings = parser_profile(*index.profile, _layout())
        if settings != active[1]:
            raise KeyError("库存与当前解析设置不符")
        historical = code != active[0]
        target = target_rows(index.books.get(name, ()), name, cid)
        if Path(name).suffix.lower() == ".pdf":
            if historical and all("page_span" not in r and "page_origin" not in r for r in target.values()):
                if index.plain_pdfs.get(name) != caption_policy():
                    raise KeyError("无法核对旧版文档伴随记录")
                return replay(target, dict(settings)), True
            if _retired(target, cid, current_page, historical):
                return None, False
        elif historical:
            raise KeyError("旧库存缺少可核页版本")
        return resolve(target[cid], historical), historical

    unknown = previous = None
    if resident is not None:
        try:
            previous, historical = lookup(resident.index)
        except KeyError as exc:
            unknown = exc
        else:
            if previous is not None and not historical:
                return previous
    disk = _disk_inventory()
    if disk is not None:
        location, historical = lookup(BookIndex.build(*disk, _layout()))
        if location is not None and not historical:
            return location
        if resident is not None and previous != location:
            raise KeyError("两份库存位置不一致")
        previous = location
    if unknown is not None:
        raise unknown
    return previous


def _write_disk(sig_json: list, chunks: list[Chunk]) -> None:
    try:
        _CACHE_FILE.parent.mkdir(parents=True, exist_ok=True)
        tmp = _CACHE_FILE.with_suffix(".tmp")
        tmp.write_text(
            json.dumps({"sig": sig_json, "chunks": chunks}, ensure_ascii=False),
            encoding="utf-8",
        )
        tmp.replace(_CACHE_FILE)
    except Exception:  # noqa: BLE001
        logger.warning("写切块缓存失败（不影响本次加载）")


def clear_chunks() -> None:
    """上传/重建前清空进程内切块缓存。"""
    _publish(None, None)


def drop_doc_from_cache(doc_id: str) -> list[Chunk] | None:
    """缓存已热时就地去掉该书切块并返回新列表；未加载则返回 None（调用方再 load）。"""
    want = (doc_id or "").strip()
    with _lock:
        if _chunks is None or not want:
            return None
        retained = [c for c in _chunks if str(c.get("doc_id") or "") != want]
        return _publish(None, retained)


def load_chunks(*, enhance: bool = False) -> list[Chunk]:
    """返回 data/（含 uploads）下全部支持格式的切块；进程内缓存。

    data/ 里一张支持的文件都没有时直接报错，不再偷偷改去读「默认年报」——
    默认 PDF 若存在，本来就会被 list_data_files 扫到；空目录应明确失败。
    单本解析失败（如坏 EPUB）跳过并打日志，不拖垮整库加载/删书重建。
    """
    if corpus := current_corpus():
        return corpus.rows()
    sig = _signature()
    sig_json = _sig_json(sig)
    with _lock:
        if not enhance and _chunks is not None and sig == _sig:
            return _chunks
        cold = _chunks is None
    if not enhance and cold:
        cached = _read_disk(sig_json)
        if cached:
            return _publish(sig, cached)
    files = list_data_files()
    if not files:
        raise FileNotFoundError(
            "在 data/ 下没有找到可入库的 .pdf/.txt/.md/.epub。"
            "请在网页导入书籍，或把文档放进 data/ 后再提问。"
        )
    merged: list[Chunk] = []
    for path in files:
        try:
            merged.extend(ingest_path(path, enhance=enhance))
        except Exception as exc:
            logger.warning("跳过无法解析的书 %s：%s", path.name, exc)
    if not merged:
        raise FileNotFoundError(
            "data/ 下的文件都无法解析成切块。请检查 EPUB/PDF 是否损坏后重新导入。"
        )
    _publish(sig, merged)
    _write_disk(sig_json, merged)
    return merged


if __name__ == "__main__":
    chunks = load_chunks()
    print(len(chunks))
    docs = sorted({c["doc_id"] for c in chunks})
    print("docs:", ", ".join(docs))
