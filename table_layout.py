"""Presentation-only grid positions in the immutable published reading text."""

from array import array
from dataclasses import dataclass
from io import BytesIO
from xml.etree import ElementTree
from zipfile import ZipFile

import pymupdf
from pydantic import BaseModel, ConfigDict, Field

from office_struct import _W, _text


class Cell(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    end: int = Field(ge=0)
    colspan: int = Field(ge=1, le=64)
    rowspan: int = Field(ge=1, le=500)


class Grid(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    start: int = Field(ge=0)
    end: int = Field(gt=0)
    page: int = Field(ge=1)
    rows: list[list[Cell]] = Field(min_length=2, max_length=500)


@dataclass
class _Cell:
    text: str
    cols: int = 1
    rows: int = 1


def _word_grid(table):
    rows, above = [], {}
    width = None
    for tr in table.findall(_W + "tr"):
        if tr.find(f"{_W}trPr/{_W}gridBefore") is not None:
            return
        col, row, active = 0, [], {}
        for tc in tr.findall(_W + "tc"):
            if tc.find(".//" + _W + "tbl") is not None:
                return
            span = tc.find(f"{_W}tcPr/{_W}gridSpan")
            cols = int(span.get(_W + "val", "1")) if span is not None else 1
            if cols < 1 or col + cols > 64:
                return
            vertical = tc.find(f"{_W}tcPr/{_W}vMerge")
            value = _text(tc, _W + "t")
            if vertical is not None and vertical.get(_W + "val", "continue") == "continue":
                origin = above.get(col)
                if not origin or origin.cols != cols or value:
                    return
                origin.rows += 1
                active[col] = origin
            else:
                cell = _Cell(value, cols)
                row.append(cell)
                if vertical is not None:
                    active[col] = cell
            col += cols
        if col < 2 or width is not None and width != col or not row:
            return
        width, above = col, active
        rows.append(row)
    return rows if 2 <= len(rows) <= 500 else None


def _word_tables(source):
    with ZipFile(BytesIO(source)) as doc:
        entry = doc.getinfo("word/document.xml")
        if entry.file_size > 16_000_000:
            return
        root = ElementTree.fromstring(doc.read(entry))
    for table in root.iter(_W + "tbl"):
        if rows := _word_grid(table):
            yield rows


def _pdf_tables(page):
    # Only accept explicit grids with a complete, ordered text layer.
    paths = page.get_drawings()
    if not paths or len(paths) > 2500:
        return
    for table in page.find_tables(paths=paths).tables:
        if not 2 <= table.col_count <= 64 or not 2 <= table.row_count <= 500:
            continue
        values = table.extract()
        if any(len(row) != table.col_count or None in row for row in values):
            continue
        yield [[_Cell(text) for text in row] for row in values]


def _index(text):
    positions = array("I", (i for i, char in enumerate(text) if not char.isspace()))
    return "".join(text.split()), positions


def _align(rows, index, offset, starts):
    compact, positions = index
    key = "".join("".join(c.text.split()) for row in rows for c in row)
    start = compact.find(key)
    if len(key) < 4 or start < 0 or compact.find(key, start + 1) >= 0:
        return
    cursor = start
    left = offset + positions[start]
    right = offset + positions[start + len(key) - 1] + 1
    if right - left > 120_000:
        return
    page = next(p for p, a, b in starts if a <= left < b)
    result = []
    for row in rows:
        cells = []
        for cell in row:
            count = len("".join(cell.text.split()))
            if count:
                a = offset + positions[cursor]
                cursor += count
                b = offset + positions[cursor - 1] + 1
                if any(a < origin < b for _, origin, _ in starts):
                    return
            end = right if cursor == start + len(key) else offset + positions[cursor]
            cells.append(dict(end=end, colspan=cell.cols, rowspan=cell.rows))
        result.append(cells)
    return dict(start=left, end=right, page=page, rows=result)


def layouts(source, suffix, units, text, separator):
    if suffix not in {".docx", ".pdf"} or len(text) > 2_000_000:
        return []
    starts, grids, base = [], [], 0
    for number, unit in units:
        starts.append((number, base, base + len(unit)))
        base += len(unit) + len(separator)
    try:
        if suffix == ".docx":
            index = _index(text)
            for i, rows in enumerate(_word_tables(source)):
                if i >= 100:
                    break
                if grid := _align(rows, index, 0, starts):
                    grids.append(grid)
        else:
            with pymupdf.open("pdf", stream=source) as pdf:
                for number, offset, _ in starts[:60]:
                    page = pdf[number - 1]
                    raw = page.get_text()
                    if not raw or not text.startswith(raw, offset):
                        continue
                    index = _index(raw)
                    for rows in _pdf_tables(page):
                        if grid := _align(rows, index, offset, [(number, offset, offset + len(raw))]):
                            grids.append(grid)
    except Exception:
        # Invalid layout metadata must never suppress access to the original text.
        return []
    grids.sort(key=lambda grid: grid["start"])
    return [grid for i, grid in enumerate(grids)
            if (not i or grids[i - 1]["end"] <= grid["start"])
            and (i + 1 == len(grids) or grid["end"] <= grids[i + 1]["start"])][:100]
