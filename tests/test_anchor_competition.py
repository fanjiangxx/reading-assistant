"""Ordered and competing anchors using only already extracted text."""

import unittest
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import patch

import office_struct as sut


def equal(actual, expected):
    assert actual == expected, (actual, expected)


def project(slides, pages):
    original = deepcopy((slides, pages))
    blocks = sut._slide_blocks(slides, pages)
    assert (slides, pages) == original
    return blocks


def table(*cells):
    return " ".join(cells), sut._table_markdown([row.split() for row in cells])


def expected(item):
    return "【表格结构】\n" + item[1]


class Attribution(unittest.TestCase):
    def competition(self, rival):
        slides = [(("监测", "北岸"), ["北"]), (rival, ["南"]), (("附录",), ["附"])]
        got = project(slides, ["监测 北岸", "封面", "附录"])
        equal(got, {3: ["附"]})

    def test_labels_resegmented(self):
        self.competition(("监测 北岸",))

    def test_rival_reversed(self):
        self.competition(("北岸", "监测"))

    def test_one_occurrence_cannot_supply_two_labels(self):
        equal(project([(("取样", "取样"), ["图"])], ["取样"]), {})

    def test_repeated_label_supported(self):
        equal(project([(("取样", "取样"), ["图"])], ["取样 样本 取样"]), {1: ["图"]})

    def test_same_word_cannot_be_shared_by_adjacent_phrases(self):
        equal(project([(("风向 北", "北 晴"), ["图"])], ["风向 北 晴"]), {})

    def test_page_reversed(self):
        equal(project([(("风向", "西"), ["图"])], ["西 风向"]), {})

    def test_unrelated_chartless_page_can_compete(self):
        slides = [(("甲", "乙"), ["图"]), (("甲", "丙"), [])]
        equal(project(slides, ["甲 乙 丙", "附录"]), {})

    def test_no_prefix_collision_across_tokens(self):
        slides = [(("范围", "月"), ["按月"]), (("范围", "月度"), ["汇总"])]
        equal(project(slides, ["范围 月", "范围 月度"]), {1: ["按月"], 2: ["汇总"]})

    def test_source_spans_pages_and_reappears_inside_another_table(self):
        rows = ["位置编号 一 二 三", "晨间潮位 3 2 1", "午间潮位 7 6 5"]
        short, full = table(*rows[:2]), table(*rows)
        middle = table("温度区间 高 中 低", "午间气温 9 5 2")
        pages = [*rows[:2], middle[0], full[0]]
        entries = [short, middle, full]
        wanted = {3: [expected(middle)], 4: [expected(full)]}
        equal(sut._table_blocks(entries, pages), wanted)
        equal(sut._table_blocks(entries[::-1], pages), wanted)

    def test_cross_page_match_competes_even_without_a_longer_table(self):
        lines = ["站点名称 东 南 西", "出行人数 7 5 4"]
        block = table(*lines)
        equal(sut._table_blocks([block], [*lines, block[0]]), {})

    def test_contained_middle_and_suffix(self):
        rows = ["当地时间 早 中 晚", "观测水深 5 7 2", "观测次数 3 3 3", "记录人员 甲 乙 丙"]
        full = table(*rows)
        for inner in (table(*rows[:2]), table(*rows[1:3]), table(*rows[2:])):
            with self.subTest(anchor=inner[0]):
                got = sut._table_blocks([inner, full], [full[0]])
                equal(got, {1: [expected(full)]})

    def test_partial_overlap_has_no_winner(self):
        rows = ["站点名称 东 中 西", "出行人数 7 5 4", "天气状况 雨 风 晴"]
        got = sut._table_blocks([table(*rows[:2]), table(*rows[1:])], [" ".join(rows)])
        equal(got, {})

    def test_disjoint_tables_keep_order(self):
        first, second = table("早班统计 甲", "人数 7"), table("晚班统计 乙", "人数 5")
        got = sut._table_blocks([first, second], [first[0] + "\n" + second[0]])
        equal(got, {1: [expected(first), expected(second)]})

    def test_repeated_words_count_when_in_separate_cells(self):
        item = table("站点名称 甲 乙 丙", "观测次数 3 3 3")
        equal(sut._table_blocks([item], [item[0]]), {1: [expected(item)]})
        equal(sut._table_blocks([item], [item[0][:-2]]), {})

    def test_projection_does_not_modify_ambiguous_text(self):
        rows = ["早晚测量 甲 乙 丙", "早间温度 3 4 5", "晚间温度 6 7 8"]
        short, full = table(*rows[:2]), table(*rows)
        pages = [*rows[:2], full[0]]
        chunks = [{"id": i, "page": i, "text": text} for i, text in enumerate(pages, 1)]
        original = deepcopy(chunks)
        source, preview = SimpleNamespace(suffix=".docx"), object()
        with (
            patch.object(sut.os, "getenv", return_value="1"),
            patch.object(sut, "_docx_tables", return_value=[short, full]),
            patch.object(sut, "_page_texts", return_value=pages),
        ):
            equal(sut.attach_office_structure(chunks, source, preview), 1)
            equal(sut.structure_blocks(source, preview, 3), [expected(full)])
        original[2]["text"] += "\n" + expected(full)
        equal(chunks, original)
