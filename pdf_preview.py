"""Office 文档 → PDF 统一化：入库、阅读、原件预览共用同一份 PDF。

行业做法（Docling 对旧格式、D-RAC 论文、ONLYOFFICE 文档转换服务）：
先把 Office 文档归一成 PDF，版面与分页确定后再解析；引用页号与原件页一一对应。
本模块只做“能转就转”；没有 soffice（本地直跑、精简镜像）时返回 None，
调用方退回 XML 解析（ingest_docx / ingest_pptx），不阻塞上传。
"""

from __future__ import annotations

import logging
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

import pymupdf

from pdf_input import private_target

logger = logging.getLogger(__name__)

_ROOT = Path(__file__).resolve().parent
_DATA_DIR = _ROOT / "data"
_PREVIEW_DIR = _DATA_DIR / "previews"
_SAFE = re.compile(r"[^\w.\-\u4e00-\u9fff]+", re.UNICODE)
_CONVERT_TIMEOUT = 180


def _safe_component(name: str) -> str:
    cleaned = _SAFE.sub("_", (name or "").strip())
    return cleaned.strip("._") or "document"


def preview_pdf(doc_id: str) -> Path | None:
    """按 doc_id 找已转换的 PDF；没有返回 None。"""
    cand = _PREVIEW_DIR / f"{_safe_component(doc_id)}.pdf"
    return cand if cand.is_file() else None


def _soffice() -> str | None:
    return shutil.which("soffice") or shutil.which("libreoffice")


def _convert(exe, tmp_path: Path, source: Path):
    profile = tmp_path / "profile"
    outdir = tmp_path / "out"
    outdir.mkdir()
    cmd = [
        exe,
        f"-env:UserInstallation={profile.as_uri()}",
        "--headless",
        "--norestore",
        "--convert-to",
        "pdf",
        "--outdir",
        str(outdir),
        str(source),
    ]
    env = os.environ.copy()
    env["HOME"] = str(tmp_path)
    proc = subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        timeout=_CONVERT_TIMEOUT,
        env=env,
        check=False,
    )
    return outdir, proc


def ensure_preview(src: str | Path, doc_id: str | None = None) -> Path | None:
    """把 .docx/.pptx 转成 PDF 并缓存到 data/previews/。

    已存在且比源文件新就直接复用；没有 soffice 或转换失败返回 None。
    """
    source = Path(src)
    if not source.is_file():
        return None
    name = doc_id or source.name
    target = private_target.get()
    if target and source != target.path:
        raise ValueError("预览版本不匹配")
    out = source.with_suffix(".pdf") if target else _PREVIEW_DIR / f"{_safe_component(name)}.pdf"
    if not target and out.is_file() and out.stat().st_mtime >= source.stat().st_mtime:
        return out

    exe = _soffice()
    if not exe:
        logger.info("未安装 LibreOffice，Office 文档走 XML 解析：%s", source.name)
        return None

    if not target:
        _PREVIEW_DIR.mkdir(parents=True, exist_ok=True)
    try:
        with tempfile.TemporaryDirectory(prefix="finrag-lo-") as tmp:
            tmp_path = Path(tmp)
            outdir, proc = _convert(exe, tmp_path, source)
            produced = outdir / f"{source.stem}.pdf"
            if not produced.is_file():
                pdfs = sorted(outdir.glob("*.pdf"))
                produced = pdfs[0] if pdfs else None
            if produced is None or not produced.is_file():
                if target:
                    raise ValueError("文档预览未生成")
                logger.warning(
                    "Office 转 PDF 失败 %s: rc=%s stderr=%s stdout=%s",
                    source.name,
                    proc.returncode,
                    (proc.stderr or "")[-400:],
                    (proc.stdout or "")[-400:],
                )
                return None
            if target:
                data = produced.read_bytes()
                with out.open("xb") as fp:
                    fp.write(data)
                    fp.flush()
                    os.fsync(fp.fileno())
                target.artifacts["preview"] = data
                return out
            try:
                produced.replace(out)
            except OSError:
                # /tmp 与 data 可能不在同一文件系统，replace 会 EXDEV
                shutil.move(str(produced), str(out))
            logger.info(
                "Office 转 PDF 完成 %s → %s (%s 页)",
                source.name,
                out.name,
                _page_count(out),
            )
            return out
    except subprocess.TimeoutExpired:
        if target:
            raise
        logger.warning("Office 转 PDF 超时（%ss）：%s", _CONVERT_TIMEOUT, source.name)
        return None
    except Exception:  # noqa: BLE001
        if target:
            raise
        logger.exception("Office 转 PDF 异常：%s", source.name)
        return None


def _page_count(pdf: Path) -> int:
    try:
        doc = pymupdf.open(pdf)
        try:
            return doc.page_count
        finally:
            doc.close()
    except Exception:  # noqa: BLE001
        return 0


def page_count(pdf: Path) -> int:
    return _page_count(Path(pdf))


def render_page(pdf: str | Path, page: int, dpi: int = 110) -> bytes | None:
    """渲染 PDF 第 page 页（从 1 起）为 PNG；页号越界返回 None。"""
    path = Path(pdf)
    if not path.is_file():
        return None
    try:
        doc = pymupdf.open(path)
    except Exception:  # noqa: BLE001
        logger.exception("打开 PDF 失败：%s", path)
        return None
    try:
        idx = int(page) - 1
        if idx < 0 or idx >= doc.page_count:
            return None
        pix = doc.load_page(idx).get_pixmap(dpi=max(60, min(int(dpi), 200)))
        return pix.tobytes("png")
    finally:
        doc.close()


def remove_preview(doc_id: str) -> bool:
    """删书时清掉预览 PDF（阅读本模块缓存的页面图无落盘，无需清）。"""
    cand = _PREVIEW_DIR / f"{_safe_component(doc_id)}.pdf"
    try:
        if cand.is_file():
            cand.unlink()
            return True
    except OSError:
        logger.warning("删除预览 PDF 失败：%s", cand)
    return False
