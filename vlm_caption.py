"""PDF 图表页的 VLM 说明：给“这一页的图”生成可检索的文字。

行业做法（2026）：图表不靠 OCR 猜，直接让多模态模型看整页图，产出
“标题 / 坐标轴 / 系列 / 可读数值 / 趋势”，再把这段说明并入该页文本；
检索仍走文本，引用仍回到原页。Docling 的 picture description 也是这个思路。

只在“这页确实像图表”时触发（大图，或图注 + 大量矢量绘制），按页缓存，
可用 FINRAG_VLM_CAPTION=0 关闭，FINRAG_VLM_MAX_PAGES 限制同版同策略单本尝试次数。
"""

from __future__ import annotations

import base64
import json
import logging
import os
import re
import threading
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, field
from hashlib import file_digest, sha256
from pathlib import Path
from time import time

import pymupdf

import metrics
from ocr import snapshot_cache_file
from pdf_input import PdfVersion, open_pdf, private_target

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
    return _CACHE_DIR / (sha256(doc_id.encode()).hexdigest() + ".v2.json")


def _legacy(doc_id: str) -> Path:
    safe = "".join(ch if ch.isalnum() or ch in "._-一-鿿" else "_" for ch in doc_id)
    return _CACHE_DIR / f"{safe}.json"


def _sig(path: Path) -> tuple[int, int]:
    st = path.stat()
    return int(st.st_size), int(st.st_mtime_ns)


def _policy() -> str:
    return sha256(json.dumps([_MODEL(), _PROMPT]).encode()).hexdigest()


def _source(path: Path) -> dict[str, str]:
    with path.open("rb") as stream:
        digest = file_digest(stream, "sha256").hexdigest()
    return {"name_sha256": sha256(path.name.encode()).hexdigest(), "sha256": digest}


def caption_version(path: Path) -> tuple[str, int, int]:
    current = _cache_file(path.name)
    try:
        source = current if current.is_file() else _legacy(path.name)
        scan = snapshot_cache_file(path)
        if not scan.is_file() and not source.is_file():
            return _policy(), 0, 0
        scan_sig = _sig(scan) if scan.is_file() else None
        size, mtime = _sig(source) if source.is_file() else (0, 0)
        return _policy() + _source(path)["sha256"] + str(scan_sig), size, mtime
    except OSError:
        return _policy(), 0, 0


@dataclass
class _PageCache:
    source: dict[str, str] | None = None
    pages: dict[str, str | float | None] = field(default_factory=dict)
    attempts: int = 0
    proofs: dict[str, str] = field(default_factory=dict)

    def caption(self, path: Path, page: str) -> str:
        value = self.pages.get(page)
        return value if isinstance(value, str) and self.source == _source(path) else ""


def _load(path: Path, sig: tuple[int, int], policy: str) -> _PageCache | None:
    current = _cache_file(path.name)
    legacy = not current.is_file()
    source = _legacy(path.name) if legacy else current
    if not source.is_file():
        return _PageCache()
    try:
        data = json.loads(source.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or not isinstance(data.get("pages"), dict):
        return None
    pages = data["pages"]
    identity = data.get("source")
    version = data.get("sig")
    if not isinstance(version, list) or len(version) != 2 or any(type(n) is not int for n in version):
        return None
    if not isinstance(identity, dict) or not re.fullmatch("[0-9a-f]{64}", str(identity.get("sha256"))):
        return None
    if identity.get("name_sha256") != sha256(path.name.encode()).hexdigest():
        return None
    if not legacy and not data.get("policy"):
        return None
    if version != list(sig):
        return _PageCache()
    if not legacy and data.get("policy") != policy:
        return _PageCache(identity)
    valid = {k: v for k, v in pages.items() if k.isdecimal() and (
        (isinstance(v, str) and v.strip()) or (not legacy and (v is None or isinstance(v, float)))
    )}
    attempts = data.get("attempts")
    return _PageCache(identity, valid, max(len(valid), attempts if type(attempts) is int else 0))


def cached_caption(pdf: str | Path, page: int) -> str:
    """Read a committed description without opening, rendering or sending a page."""
    path = Path(pdf)
    if not caption_enabled() or not path.is_file():
        return ""
    cache = _load(path, _sig(path), _policy())
    return cache.caption(path, str(page)) if cache else ""


@contextmanager
def _writer_lock(path: Path):
    _CACHE_DIR.mkdir(parents=True, exist_ok=True)
    with _cache_file(path.name).with_suffix(".lock").open("a+b") as fp:
        if os.name == "nt":
            import msvcrt

            fp.seek(0)
            msvcrt.locking(fp.fileno(), msvcrt.LK_LOCK, 1)
        else:
            import fcntl

            fcntl.flock(fp, fcntl.LOCK_EX)
        yield


def _save(path: Path, sig, policy: str, cache: _PageCache) -> None:
    data = dict(sig=sig, policy=policy, source=cache.source, pages=cache.pages, attempts=cache.attempts)
    if target := private_target.get():
        data["proofs"] = cache.proofs
        target.artifacts["captions"] = json.dumps(data, ensure_ascii=False).encode()
        return
    f = _cache_file(path.name)
    tmp = f.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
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


RENDER_DPI = 120


def _render_png(page: pymupdf.Page, dpi: int = RENDER_DPI) -> bytes:
    return page.get_pixmap(dpi=dpi).tobytes("png")


def _ask_vlm(png: bytes) -> str | None:
    from openai import OpenAI

    key = (os.getenv("DEEPSEEK_API_KEY") or "").strip()
    base = (os.getenv("DEEPSEEK_BASE_URL") or "").strip()
    if not key or not base:
        logger.info("缺少 VLM 配置，跳过图表说明")
        return None
    b64 = base64.b64encode(png).decode()
    client = OpenAI(api_key=key, base_url=base, max_retries=0)
    try:
        return _request(client, b64)
    finally:
        client.close()


def _request(client, b64: str) -> str:
    with metrics.ModelCall("vision", _MODEL()) as call:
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
        call.observe(resp)
        choice = resp.choices[0]
        if getattr(choice, "finish_reason", None) not in (None, "stop"):
            if call.outcome == "ok":
                call.outcome = "error"
            return ""
        text = (choice.message.content or "").strip()
        if not text:
            call.outcome = "error"
        return text[:600]


def page_caption(
    pdf: str | Path,
    page: int,
    *,
    page_obj: pymupdf.Page | None = None,
    text: str | None = None,
) -> str:
    """单页增强从原件独立取页。外部传来的页对象和文本无法证明同源。"""
    path = Path(pdf)
    if not path.is_file() or not caption_enabled():
        return ""
    with open_pdf(path) as (version, doc):
        if version is None or not 1 <= page <= len(doc):
            return ""
        return document_captions(version, doc, None, enhance=True, only=page).get(page, "")


def _reserve_and_request(version, cache, policy, key, png):
    cache.attempts += 1
    cache.pages[key] = time() + 60.0
    _save(version.path, version.signature, policy, cache)
    try:
        return _ask_vlm(png)
    except Exception:
        logger.warning("图表说明未完成")
        return ""


def _enhance(version, doc, texts, only, cache, policy) -> bool:
    pending = {}
    for number in (range(1, len(doc) + 1) if only is None else (only,)):
        if cache.attempts >= _max_pages():
            break
        key = str(number)
        value = cache.pages.get(key, 0)
        if value is None or isinstance(value, str) or value > time():
            continue
        try:
            page = doc[number - 1]
            text = texts[number - 1][0] if texts is not None else None
            if not looks_like_chart(page, text=text):
                continue
            png = _render_png(page)
        except Exception:
            logger.warning("图表页渲染失败")
            continue
        target = private_target.get()
        if target:
            from publication_draft import charged, reserve

            target.check(version)
            if not reserve(target.candidate, policy, _max_pages(), number, png):
                break
        caption = _reserve_and_request(version, cache, policy, key, png)
        if caption is None:
            if target:
                reserve(target.candidate, policy, _max_pages(), number, png, refund=True)
            cache.attempts -= 1
            cache.pages.pop(key)
            _save(version.path, version.signature, policy, cache)
            break
        if not caption:
            pending[key] = time() + 60.0
        elif caption.rstrip("。.!！") in ("本页没有可读图表", "没有可读图表"):
            pending[key] = None
        else:
            pending[key] = caption
            if target:
                from pdf_generation import page_proof

                cache.proofs[key] = page_proof(target.candidate.generation, version.source, policy, key, png, caption)
        if target:
            charged(target.candidate, key, png, pending[key])
    if pending:
        if policy != _policy() or not version.current():
            return False
        cache.pages.update(pending)
        _save(version.path, version.signature, policy, cache)
    return True


def document_captions(
    version: PdfVersion, doc: pymupdf.Document, texts: list[tuple[str, bool]] | None,
    *, enhance: bool, only: int | None = None,
) -> dict[int, str]:
    if not caption_enabled():
        return {}
    if target := private_target.get():
        from pdf_generation import restore_captions

        target.check(version)
        cache = _PageCache(version.source)
        policy = _policy()
        if restore_captions(target.candidate, version, doc, policy, _render_png, cache):
            if cache.pages:
                _save(version.path, version.signature, policy, cache)
        elif enhance and not _enhance(version, doc, texts, only, cache, policy):
            raise ValueError("图注版本已变化")
        target.check(version)
        return {int(i): text for i, text in cache.pages.items() if isinstance(text, str)}
    with ExitStack() as stack:
        if enhance:
            stack.enter_context(_LOCK)
            stack.enter_context(_writer_lock(version.path))
            if _sig(version.path) != version.signature:
                return {}
        policy = _policy()
        cache = _load(version.path, version.signature, policy)
        if cache is None or (cache.source is not None and cache.source != version.source):
            return {}
        if enhance:
            cache.source = version.source
            if not _enhance(version, doc, texts, only, cache, policy):
                return {}
        return {
            i: text for i in range(1, len(doc) + 1)
            if isinstance(text := cache.pages.get(str(i)), str)
        }
