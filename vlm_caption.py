"""PDF 图表页的 VLM 说明：给“这一页的图”生成可检索的文字。

行业做法（2026）：图表不靠 OCR 猜，直接让多模态模型看整页图，产出
“标题 / 坐标轴 / 系列 / 可读数值 / 趋势”，再把这段说明并入该页文本；
检索仍走文本，引用仍回到原页。Docling 的 picture description 也是这个思路。

只在“这页确实像图表”时触发（大图，或图注 + 大量矢量绘制），按页缓存，
可用 FINRAG_VLM_CAPTION=0 关闭，FINRAG_VLM_MAX_PAGES 限制单本页数。
"""

from __future__ import annotations

import base64
import json
import logging
import os
import re
import threading
from pathlib import Path

import pymupdf

logger = logging.getLogger(__name__)

_ROOT = Path(__file__).resolve().parent
_CACHE_DIR = _ROOT / "data" / "previews" / "captions"
_LOCK = threading.Lock()
_MODEL = lambda: (os.getenv("FINRAG_VLM_MODEL") or "qwen3-vl-plus").strip()
_PROMPT = (
    "你在读一页 PDF 的截图。只根据这一页里看得见的图表回答，不要猜。"
    "用中文写 3～5 句：图表的标题、坐标轴/单位、图例或系列、能读出的关键数值（年份/类别对应多少）、"
    "以及主要趋势。看不清或没有图表就写“本页没有可读图表”。"
)


def caption_enabled() -> bool:
    raw = (os.getenv("FINRAG_VLM_CAPTION") or "1").strip().lower()
    return raw in ("1", "true", "yes", "on")


def _max_pages() -> int:
    try:
        return max(0, int(os.getenv("FINRAG_VLM_MAX_PAGES") or 20))
    except ValueError:
        return 20


def _cache_file(doc_id: str) -> Path:
    safe = "".join(ch if ch.isalnum() or ch in "._-一-鿿" else "_" for ch in doc_id)
    return _CACHE_DIR / f"{safe}.json"


def _sig(path: Path) -> tuple[int, int]:
    st = path.stat()
    return (int(st.st_size), int(st.st_mtime_ns))


def _load(path: Path, sig: tuple[int, int]) -> dict[str, str]:
    f = _cache_file(path.name)
    if not f.is_file():
        return {}
    try:
        data = json.loads(f.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return {}
    if tuple(data.get("sig") or ()) != sig:
        return {}
    return {str(k): str(v) for k, v in (data.get("pages") or {}).items()}


def _save(path: Path, sig: tuple[int, int], pages: dict[str, str]) -> None:
    _CACHE_DIR.mkdir(parents=True, exist_ok=True)
    f = _cache_file(path.name)
    tmp = f.with_suffix(".tmp")
    tmp.write_text(
        json.dumps({"sig": list(sig), "pages": pages}, ensure_ascii=False),
        encoding="utf-8",
    )
    tmp.replace(f)


def looks_like_chart(page: pymupdf.Page, text: str | None = None) -> bool:
    """大图，或“图注 + 大量矢量绘制”（很多年报的图表是矢量画的）。"""
    area = page.rect.width * page.rect.height
    try:
        infos = page.get_image_info()
    except Exception:  # noqa: BLE001
        infos = []
    if text is None:
        text = page.get_text() or ""
    has_fig_caption = bool(re.search(r"图\s*\d|图\s*[一二三四五六七八九十]", text))
    # 封面/扉页：大字 + 大图但没有图注，不当作图表
    if len(text.strip()) < 80 and not has_fig_caption:
        return False
    for info in infos:
        x0, y0, x1, y1 = info.get("bbox") or (0, 0, 0, 0)
        if (x1 - x0) * (y1 - y0) >= area * 0.08:
            return True
    if has_fig_caption:
        try:
            if len(page.get_drawings()) >= 50:
                return True
        except Exception:  # noqa: BLE001
            pass
    return False


def _render_png(page: pymupdf.Page, dpi: int = 120) -> bytes:
    return page.get_pixmap(dpi=dpi).tobytes("png")


def _ask_vlm(png: bytes) -> str:
    from openai import OpenAI

    key = (os.getenv("DEEPSEEK_API_KEY") or "").strip()
    base = (os.getenv("DEEPSEEK_BASE_URL") or "").strip()
    if not key or not base:
        logger.info("缺少 VLM 配置，跳过图表说明")
        return ""
    b64 = base64.b64encode(png).decode()
    client = OpenAI(api_key=key, base_url=base)
    resp = client.chat.completions.create(
        model=_MODEL(),
        messages=[
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": _PROMPT},
                    {
                        "type": "image_url",
                        "image_url": {"url": "data:image/png;base64," + b64},
                    },
                ],
            }
        ],
        max_tokens=400,
        temperature=0.1,
    )
    text = (resp.choices[0].message.content or "").strip()
    return text[:600]


def page_caption(
    pdf: str | Path,
    page: int,
    *,
    page_obj: pymupdf.Page | None = None,
    text: str | None = None,
) -> str:
    """第 page 页（从 1 起）的图表说明；不是图表页/失败返回空。

    page_obj/text 由调用方传入可避免重复打开/抽取页面（整本入库时很关键）。
    """
    path = Path(pdf)
    if not path.is_file() or not caption_enabled():
        return ""
    sig = _sig(path)
    with _LOCK:
        pages = _load(path, sig)
        key = str(int(page))
        if key in pages:
            return pages[key]
        if len(pages) >= _max_pages():
            return ""
        doc = None
        try:
            if page_obj is not None:
                pg = page_obj
            else:
                doc = pymupdf.open(path)
                idx = int(page) - 1
                if idx < 0 or idx >= doc.page_count:
                    return ""
                pg = doc.load_page(idx)
            if not looks_like_chart(pg, text=text):
                return ""
            png = _render_png(pg)
        finally:
            if doc is not None:
                doc.close()
        try:
            caption = _ask_vlm(png)
        except Exception:  # noqa: BLE001
            logger.exception("VLM 图表说明失败：%s p.%s", path.name, page)
            return ""
        if not caption or "没有可读图表" in caption:
            return ""
        pages[key] = caption
        _save(path, sig, pages)
        return caption