"""Printed text determines every displayed table boundary."""

from io import BytesIO
from zipfile import ZipFile

import pymupdf
import pytest

from job_state import Pending
from published_book import Selection, checked
from table_layout import layouts


def word(rows):
    xml = '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:tbl>'
    for row in rows:
        xml += "<w:tr>"
        for text, props in row:
            xml += f"<w:tc><w:tcPr>{props}</w:tcPr><w:t>{text}</w:t></w:tc>"
        xml += "</w:tr>"
    buf = BytesIO()
    with ZipFile(buf, "w") as doc:
        doc.writestr("word/document.xml", xml + "</w:tbl></w:document>")
    return buf.getvalue()


def test_word_offsets_across_pages_and_merged_rows():
    source = word([
        [("月份", '<w:vMerge w:val="restart"/>'), ("金额", '<w:gridSpan w:val="2"/>')],
        [("", "<w:vMerge/>"), ("元", ""), ("美元", "")],
        [("一月", ""), ("1.005", ""), ("20", "")],
    ])
    units = [(1, "📚记录\n月份\n金额\n元\n美元"), (2, "一月\n1.005\n20\n其他")]
    text = "\n\n".join(t for _, t in units)
    grid, = layouts(source, ".docx", units, text, "\n\n")
    assert grid["start"] == text.index("月份")
    assert grid["end"] == text.index("20") + 2
    assert grid["rows"][0][0]["rowspan"] == 2
    assert grid["rows"][0][1]["colspan"] == 2
    assert grid["rows"][2][1]["end"] == text.index("20")
    intent = Selection(part="text", doc_id="test.docx")
    payload = dict(doc_id=intent.doc_id, part="text", version="a"*64,
                   data=dict(text=text, char_count=len(text), tables=[grid]))
    assert checked(intent, payload) == payload
    grid["end"] += 1
    with pytest.raises(Pending):
        checked(intent, payload)


def test_missing_ambiguous_and_uneven_layouts_preserve_text():
    source = word([[("时间", ""), ("地点", "")], [("7:30", ""), ("南岸", "")]])
    for text in ("时间 地点 7:30 北岸", "时间 地点 7:30 南岸 " * 2):
        assert layouts(source, ".docx", [(1, text)], text, "\n\n") == []
    assert layouts(b"invalid", ".docx", [(1, "there")], "there", "\n\n") == []
    assert not layouts(word([[("只有", "")], [("一列", "")]]), ".docx", [(1, "只有一列")], "只有一列", "\n\n")


def test_native_pdf_exact_grid():
    with pymupdf.open() as doc:
        page = doc.new_page()
        for pos in (20, 120, 220):
            page.draw_line((20, pos), (220, pos))
            page.draw_line((pos, 20), (pos, 220))
        for x, y, label in [(40, 60, "time"), (140, 60, "rate"), (40, 160, "07:30"), (140, 160, "1.05%")]:
            page.insert_text((x, y), label)
        raw = page.get_text()
        source = doc.tobytes()
    grid, = layouts(source, ".pdf", [(1, raw)], raw, "\n\n")
    assert raw[grid["rows"][1][0]["end"]:grid["end"]] == "1.05%"
