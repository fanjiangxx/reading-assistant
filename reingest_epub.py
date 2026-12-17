"""按当前切块/顺序规则重灌 data/ 下所有 EPUB。

切块规则或阅读顺序（spine）变更后跑一次：旧的 chunk id 和页码会失效，
不重灌就会出现"索引里还是旧顺序"。向量按 doc_id 更新，BM25 全量重建。
"""

from __future__ import annotations

from project_env import config_errors


def main(publications=None) -> int:
    if publications is not None:
        rebuilt = publications.rebuild_all(".epub")
        print(f"已按版本重建 {len(rebuilt)} 份 EPUB")
        return 0

    from ingest_pdf import list_data_files
    from reindex import upsert_document

    targets = [p for p in list_data_files() if p.suffix.lower() == ".epub"]
    if not targets:
        print("data/ 下没有 EPUB，跳过")
        return 0

    for path in targets:
        info = upsert_document(path)
        print(
            f"{path.name}: 切块 {info['chunks']}，"
            f"删旧 {info['deleted_chunks']}，写新 {info['added_chunks']}"
        )
    return 0


if __name__ == "__main__":
    with config_errors(__name__):
        raise SystemExit(main())
