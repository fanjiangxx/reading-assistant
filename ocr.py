"""扫描件 OCR 兜底：页面没有文本层时，渲染成图再走 Tesseract（chi_sim+eng）。

行业做法：数字原生 PDF 直接抽文本；扫描件才 OCR，且按页缓存，避免每次提问都重跑。
本模块只在“文本层几乎为空”时被调用（ingest_pdf / book_view），可用 FINRAG_OCR=0 关闭。
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import threading
from hashlib import sha256
from pathlib import Path

import pymupdf

from pdf_input import PdfVersion, private_target

logger = logging.getLogger(__name__)

_ROOT = Path(__file__).resolve().parent
_DATA_DIR = _ROOT / "data"
_CACHE_DIR = _DATA_DIR / "previews" / "ocr"
_LOCK = threading.Lock()


def ocr_enabled() -> bool:
    raw = (os.getenv("FINRAG_OCR") or "1").strip().lower()
    return raw in ("1", "true", "yes", "on")


def ocr_available() -> bool:
    return bool(shutil.which("tesseract"))


def _cache_file(doc_id: str) -> Path:
    safe = "".join(ch if ch.isalnum() or ch in "._-一-鿿" else "_" for ch in doc_id)
    return _CACHE_DIR / f"{safe}.json"


def _file_sig(path: Path) -> tuple[int, int]:
    st = path.stat()
    return (int(st.st_size), int(st.st_mtime_ns))


def _read_cache(path: Path, sig: tuple[int, int]) -> dict[str, str]:
    f = _cache_file(path.name)
    if not f.is_file():
        return {}
    try:
        data = json.loads(f.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return {}
    if tuple(data.get("sig") or ()) != sig:
        return {}
    pages = data.get("pages") or {}
    return {str(k): str(v) for k, v in pages.items()}


def _write_cache(path: Path, sig: tuple[int, int], pages: dict[str, str]) -> None:
    _CACHE_DIR.mkdir(parents=True, exist_ok=True)
    f = _cache_file(path.name)
    tmp = f.with_suffix(".tmp")
    tmp.write_text(
        json.dumps({"sig": list(sig), "pages": pages}, ensure_ascii=False),
        encoding="utf-8",
    )
    tmp.replace(f)


def _run_tesseract(png: bytes) -> str:
    from io import BytesIO

    try:
        import pytesseract
        from PIL import Image
    except Exception:  # noqa: BLE001
        logger.warning("pytesseract/Pillow 不可用，跳过 OCR")
        return ""
    img = Image.open(BytesIO(png))
    try:
        return pytesseract.image_to_string(
            img, lang="chi_sim+eng", config="--psm 3"
        ).strip()
    except Exception:  # noqa: BLE001
        logger.exception("Tesseract OCR 失败")
        return ""


def page_text(pdf: str | Path, page: int, dpi: int = 200) -> str:
    """OCR 第 page 页（从 1 起），结果按文件签名缓存。"""
    path = Path(pdf)
    if not path.is_file() or not ocr_enabled() or not ocr_available():
        return ""
    sig = _file_sig(path)
    with _LOCK:
        pages = _read_cache(path, sig)
        key = str(int(page))
        if key in pages:
            return pages[key]
        try:
            doc = pymupdf.open(path)
        except Exception:  # noqa: BLE001
            logger.exception("打开 PDF 失败，跳过 OCR：%s", path)
            return ""
        try:
            idx = int(page) - 1
            if idx < 0 or idx >= doc.page_count:
                return ""
            png = doc.load_page(idx).get_pixmap(dpi=dpi).tobytes("png")
        finally:
            doc.close()
        text = _run_tesseract(png)
        pages[key] = text
        _write_cache(path, sig, pages)
        return text


def snapshot_cache_file(path: Path) -> Path:
    return _CACHE_DIR / "v2" / (sha256(path.name.encode()).hexdigest() + ".json")


def _snapshot_pages(path: Path, source: dict) -> dict[str, str]:
    if path.is_file():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        if isinstance(data, dict) and data.get("source") == source:
            pages = data.get("pages")
            if isinstance(pages, dict):
                return {k: v for k, v in pages.items() if isinstance(v, str) and v.strip()}
    return {}


def snapshot_text(
    version: PdfVersion | None, page: pymupdf.Page, number: int, dpi: int = 200,
) -> str:
    if not ocr_enabled() or not ocr_available():
        return ""
    with _LOCK:
        if version is None:
            return _run_tesseract(page.get_pixmap(dpi=dpi).tobytes("png"))
        source = dict(version.source, dpi=dpi)
        target = private_target.get()
        if target:
            target.check(version)
            pages = json.loads(target.artifacts["ocr"])["pages"] if "ocr" in target.artifacts else {}
        else:
            path = snapshot_cache_file(version.path)
            pages = _snapshot_pages(path, source)
        key = str(number)
        if key in pages:
            return pages[key]
        text = _run_tesseract(page.get_pixmap(dpi=dpi).tobytes("png"))
        if text:
            pages[key] = text
            if target:
                target.check(version)
                target.artifacts["ocr"] = json.dumps(dict(source=source, pages=pages)).encode()
                return text
            try:
                path.parent.mkdir(parents=True, exist_ok=True)
                tmp = path.with_suffix(f".{os.getpid()}.tmp")
                payload = json.dumps(dict(source=source, pages=pages), ensure_ascii=False)
                tmp.write_text(payload, encoding="utf-8")
                tmp.replace(path)
            except OSError:
                logger.warning("扫描页识别结果未缓存")
        return text
