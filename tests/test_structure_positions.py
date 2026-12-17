"""Only point columns, slide descriptors and already-extracted page strings."""
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import office_struct as sut

CATS = [("0", "春"), ("1", "夏"), ("2", "秋")]
PARTS = [("back", "part8.xml"), ("front", "part3.xml")]
SLIDES = {"part8.xml": (("风力", "北岸"), ["北图"]),
          "part3.xml": (("风力", "南岸"), ["南图"])}
PAGES = ["风力\n北岸", "风力\n南岸"]
TABLE = "站点名称 东区 日均读数 27"
OTHER = "站点名称 西区 日均读数 19"


def equal(actual, expected):
    assert actual == expected, (actual, expected)


class Positions(unittest.TestCase):
    model = sut

    def chart(self, values, cats=CATS):
        return self.model._render_chart("", [("", cats, values)])

    def mapped(self, order=("back", "front"), refs=PARTS, slides=SLIDES, pages=PAGES):
        names = self.model._slide_order(order, refs)
        return self.model._slide_blocks([slides[k] for k in names], pages)

    def test_sparse_values(self):
        equal(self.chart([("0", "3"), ("2", "9")]), "【图表】春=3，夏=，秋=9")

    def test_scrambled_both_columns(self):
        got = self.chart([("1", "0"), ("2", "9"), ("0", "-2")], CATS[::-1])
        equal(got, "【图表】春=-2，夏=0，秋=9")

    def test_complete(self):
        equal(self.chart([("0", "3"), ("1", "0"), ("2", "9")]),
                         "【图表】春=3，夏=0，秋=9")

    def test_independent_series(self):
        rows = [("甲", CATS, [("1", "9")]), ("乙", [("0", "东"), ("2", "南")],
                [("2", "4"), ("0", "5")])]
        equal(self.model._render_chart("题", rows), "【图表】题：甲：春=，夏=9，秋=；乙：东=5，南=4")

    def test_missing_category(self):
        got = self.chart([("0", "3"), ("1", "4"), ("2", "9")], CATS[::2])
        equal(got, "【图表】春=3，秋=9")

    def test_no_categories(self):
        equal(self.chart([("0", "1")], []), "")

    def test_all_missing_values(self):
        equal(self.chart([]), "【图表】春=，夏=，秋=")

    def test_empty(self):
        equal(self.model._render_chart("标题", []), "")

    def test_explicit_blank(self):
        equal(self.chart([("0", "3"), ("1", ""), ("2", "9")]), "【图表】春=3，夏=，秋=9")

    def test_duplicate_values(self):
        got = self.chart([("0", "3"), ("01", "7"), ("1", "8"), ("2", "9")])
        equal(got, "【图表】春=3，夏=，秋=9")

    def test_repeat_value_identical(self):
        equal(self.chart([("1", "7"), ("1", "7")]), "【图表】春=，夏=，秋=")

    def test_duplicate_category(self):
        got = self.chart([("0", "3"), ("1", "8"), ("2", "9")], [*CATS, ("1", "冬")])
        equal(got, "【图表】春=3，秋=9")

    def test_missing_invalid_index(self):
        got = self.chart([(None, "4"), ("-1", "5"), ("", "2"), ("2", "9")])
        equal(got, "【图表】春=，夏=，秋=9")

    def test_sparse_indices_no_padding(self):
        got = self.chart([("4294967295", "x"), ("4294967296", "y")],
                         [("4294967296", "越"), ("4294967295", "末")])
        equal(got, "【图表】末=x")

    def test_duplicate_label_not_duplicate_index(self):
        got = self.chart([("2", "6"), ("0", "4")], [("0", "东"), ("2", "东")])
        equal(got, "【图表】东=4，东=6")

    def test_whole_pairs_only(self):
        got = self.chart([("0", "8"), ("1", "9" * sut._MAX_BLOCK)])
        equal(got, "【图表】春=8")

    def test_presentation_positions_not_part_numbers(self):
        equal(self.mapped(), {1: ["北图"], 2: ["南图"]})

    def test_relation_list_unordered(self):
        equal(self.mapped(refs=PARTS[::-1]), {1: ["北图"], 2: ["南图"]})

    def test_natural_order_control(self):
        refs = [("back", "part1.xml"), ("front", "part2.xml")]
        slides = dict(zip([k for _, k in refs], SLIDES.values(), strict=True))
        equal(self.mapped(refs=refs, slides=slides), {1: ["北图"], 2: ["南图"]})

    def test_ambiguous_relationship(self):
        equal(self.mapped(refs=[*PARTS, ("front", "part8.xml")]), {})

    def test_missing_relationship(self):
        equal(self.mapped(refs=PARTS[:1]), {})

    def test_duplicate_reference(self):
        equal(self.mapped(order=["back", "back"]), {})

    def test_no_order(self):
        equal(self.mapped(order=[]), {})

    def test_extra_preview_page(self):
        equal(self.mapped(pages=["封面", *PAGES]), {})

    def test_reordered_preview(self):
        equal(self.mapped(pages=PAGES[::-1]), {})

    def test_duplicate_page_text(self):
        equal(self.mapped(pages=PAGES[:1] * 2), {})

    def test_source_duplicate_anchors(self):
        dup = dict(SLIDES)
        dup["part3.xml"] = (SLIDES["part8.xml"][0], ["南图"])
        equal(self.mapped(slides=dup), {})

    def test_title_only_not_enough(self):
        equal(self.mapped(pages=["风力\n山间", "风力\n海上"]), {})

    def test_only_one_slide_has_evidence(self):
        equal(self.mapped(pages=[PAGES[0], "风力\n改文"]), {1: ["北图"]})

    def test_missing_anchor(self):
        slides = dict(SLIDES)
        slides["part8.xml"] = ((), ["北图"])
        equal(self.mapped(slides=slides), {2: ["南图"]})

    def test_whitespace_and_chart_order(self):
        slides = dict(SLIDES)
        slides["part8.xml"] = (SLIDES["part8.xml"][0], ["北图", "风向"])
        equal(self.mapped(slides=slides, pages=[" 风力   北岸 ", PAGES[1]]),
                         {1: ["北图", "风向"], 2: ["南图"]})

    def test_table_single(self):
        equal(self.model._table_blocks([(TABLE, "表一")], [TABLE]),
                         {1: ["【表格结构】\n表一"]})

    def test_repeated_first_cell(self):
        equal(self.model._table_blocks([(TABLE, "表一")], [OTHER, TABLE]),
                         {2: ["【表格结构】\n表一"]})

    def test_two_distinct_tables(self):
        got = self.model._table_blocks([(TABLE, "表一"), (OTHER, "表二")], [OTHER, TABLE])
        equal(got, {1: ["【表格结构】\n表二"], 2: ["【表格结构】\n表一"]})

    def test_table_repeated_across_pages(self):
        equal(self.model._table_blocks([(TABLE, "表一")], [TABLE, TABLE]), {})

    def test_table_duplicated_in_source(self):
        equal(self.model._table_blocks([(TABLE, "表一"), (TABLE, "表二")], [TABLE]), {})

    def test_mismatched_body(self):
        equal(self.model._table_blocks([(TABLE, "表一")], [OTHER]), {})

    def test_no_substring_value(self):
        equal(self.model._table_blocks([(TABLE, "表一")], [TABLE + "0"]), {})

    def test_no_cross_page_table(self):
        equal(self.model._table_blocks([(TABLE, "表一")], ["站点名称 东区", "日均读数 27"]), {})

    def test_whitespace_table(self):
        got = self.model._table_blocks([(TABLE, "表一")], ["站点名称\n东区\n日均读数  27\n"])
        equal(got, {1: ["【表格结构】\n表一"]})

    def test_empty_table_list(self):
        equal(self.model._table_blocks([], [TABLE]), {})


class Projection(unittest.TestCase):
    def setUp(self):
        opt = patch.object(sut.os, "getenv", return_value="1")
        opt.start()
        self.addCleanup(opt.stop)

    def check_blocks(self, suffix, getter, raw, pages, blocks):
        source = SimpleNamespace(suffix=suffix, name="synthetic")
        preview = object()
        chunks = [{"page": i, "id": i, "text": text} for i, text in enumerate(pages, 1)]
        with (
            patch.object(sut, getter, return_value=raw),
            patch.object(sut, "_page_texts", return_value=pages),
        ):
            equal(sut.attach_office_structure(chunks, source, preview), len(blocks))
            for page, text in enumerate(pages, 1):
                expected = blocks.get(page, [])
                equal(sut.structure_blocks(source, preview, page), expected)
                appended = "".join("\n" + item for item in expected)
                equal(chunks[page - 1], {"page": page, "id": page, "text": text + appended})
            equal(sut.structure_blocks(source, None, 1), [])
            equal(sut.structure_blocks(source, preview, 0), [])

    def test_chart_projection(self):
        chart = sut._render_chart("", [("", CATS, [("2", "9"), ("0", "3")])])
        self.check_blocks(".pptx", "_pptx_charts", [(("风力", "北岸"), [chart]), (("风力", "南岸"), [])],
                          PAGES, {1: ["【图表】春=3，夏=，秋=9"]})

    def test_unverified_charts(self):
        self.check_blocks(".pptx", "_pptx_charts", list(SLIDES.values()), PAGES[::-1], {})

    def test_table_projection(self):
        self.check_blocks(".docx", "_docx_tables", [(TABLE, "内容")], [OTHER, TABLE],
                          {2: ["【表格结构】\n内容"]})

    def test_ambiguous_tables(self):
        self.check_blocks(".docx", "_docx_tables", [(TABLE, "表")], [TABLE, TABLE], {})

    def test_invalid_and_empty_are_distinct(self):
        doc = SimpleNamespace(suffix=".docx", name="synthetic")
        with (
            patch.object(sut, "_docx_tables", return_value=[]),
            patch.object(sut, "_page_texts") as pages,
            patch.object(sut.logger, "exception") as error,
        ):
            equal(sut.structure_blocks(doc, object(), 1), [])
            error.assert_not_called()
            pages.assert_not_called()
        with (
            patch.object(sut, "_docx_tables", side_effect=ValueError),
            patch.object(sut.logger, "exception") as error,
        ):
            equal(sut.structure_blocks(doc, object(), 1), [])
            error.assert_called_once()
