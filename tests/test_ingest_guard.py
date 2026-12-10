"""入库入口：坏 DOCX/PPTX 必须报错，不能被 LibreOffice 当纯文本收进库。"""

import pytest

from ingest_pdf import ingest_path


def test_corrupt_docx_is_rejected(tmp_path):
    bad = tmp_path / "bad.docx"
    bad.write_bytes(b"this is not a zip file")
    with pytest.raises(ValueError, match="不是有效的 DOCX"):
        ingest_path(bad)


def test_corrupt_pptx_is_rejected(tmp_path):
    bad = tmp_path / "bad.pptx"
    bad.write_bytes(b"not a zip either")
    with pytest.raises(ValueError, match="不是有效的 PPTX"):
        ingest_path(bad)


def test_unknown_suffix_is_rejected(tmp_path):
    bad = tmp_path / "note.xlsx"
    bad.write_bytes(b"x")
    with pytest.raises(ValueError, match="暂不支持的格式"):
        ingest_path(bad)