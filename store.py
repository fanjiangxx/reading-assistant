"""切块名单。import 时不读文件；第一次 load_chunks() 才解析 data/ 下支持的格式。"""

from __future__ import annotations

import json
import logging
import os
from pathlib import Path

from ingest_pdf import Chunk, ingest_path, list_data_files
from vlm_caption import caption_version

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
    global _chunks, _sig
    _chunks = None
    _sig = None


def drop_doc_from_cache(doc_id: str) -> list[Chunk] | None:
    """缓存已热时就地去掉该书切块并返回新列表；未加载则返回 None（调用方再 load）。"""
    global _chunks, _sig
    want = (doc_id or "").strip()
    if _chunks is None or not want:
        return None
    _chunks = [c for c in _chunks if str(c.get("doc_id") or "") != want]
    _sig = None
    return _chunks


def load_chunks(*, enhance: bool = False) -> list[Chunk]:
    """返回 data/（含 uploads）下全部支持格式的切块；进程内缓存。

    data/ 里一张支持的文件都没有时直接报错，不再偷偷改去读「默认年报」——
    默认 PDF 若存在，本来就会被 list_data_files 扫到；空目录应明确失败。
    单本解析失败（如坏 EPUB）跳过并打日志，不拖垮整库加载/删书重建。
    """
    global _chunks, _sig
    sig = _signature()
    sig_json = _sig_json(sig)
    if not enhance and _chunks is not None and sig == _sig:
        return _chunks
    if not enhance and _chunks is None:
        cached = _read_disk(sig_json)
        if cached:
            _chunks = cached
            _sig = sig
            return _chunks
    if enhance or _chunks is None or sig != _sig:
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
        _chunks = merged
        _sig = sig
        _write_disk(sig_json, merged)
    return _chunks


if __name__ == "__main__":
    chunks = load_chunks()
    print(len(chunks))
    docs = sorted({c["doc_id"] for c in chunks})
    print("docs:", ", ".join(docs))
