"""切块名单。import 时不读文件；第一次 load_chunks() 才解析 data/ 下支持的格式。"""

from __future__ import annotations

import logging

from ingest_pdf import Chunk, ingest_path, list_data_files

logger = logging.getLogger(__name__)

_chunks: list[Chunk] | None = None


def clear_chunks() -> None:
    """上传/重建前清空进程内切块缓存。"""
    global _chunks
    _chunks = None


def drop_doc_from_cache(doc_id: str) -> list[Chunk] | None:
    """缓存已热时就地去掉该书切块并返回新列表；未加载则返回 None（调用方再 load）。"""
    global _chunks
    want = (doc_id or "").strip()
    if _chunks is None or not want:
        return None
    _chunks = [c for c in _chunks if str(c.get("doc_id") or "") != want]
    return _chunks


def load_chunks() -> list[Chunk]:
    """返回 data/（含 uploads）下全部支持格式的切块；进程内缓存。

    data/ 里一张支持的文件都没有时直接报错，不再偷偷改去读「默认年报」——
    默认 PDF 若存在，本来就会被 list_data_files 扫到；空目录应明确失败。
    单本解析失败（如坏 EPUB）跳过并打日志，不拖垮整库加载/删书重建。
    """
    global _chunks
    if _chunks is None:
        files = list_data_files()
        if not files:
            raise FileNotFoundError(
                "在 data/ 下没有找到可入库的 .pdf/.txt/.md/.epub。"
                "请在网页导入书籍，或把文档放进 data/ 后再提问。"
            )
        merged: list[Chunk] = []
        for path in files:
            try:
                merged.extend(ingest_path(path))
            except Exception as exc:
                logger.warning("跳过无法解析的书 %s：%s", path.name, exc)
        if not merged:
            raise FileNotFoundError(
                "data/ 下的文件都无法解析成切块。请检查 EPUB/PDF 是否损坏后重新导入。"
            )
        _chunks = merged
    return _chunks


if __name__ == "__main__":
    chunks = load_chunks()
    print(len(chunks))
    docs = sorted({c["doc_id"] for c in chunks})
    print("docs:", ", ".join(docs))
