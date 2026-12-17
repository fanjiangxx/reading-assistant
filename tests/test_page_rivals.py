"""Only normalized source strings, slide labels and page text arrays."""

import unittest
from copy import deepcopy

import office_struct as sut


def table(*rows):
    return " ".join(rows), sut._table_markdown([row.split() for row in rows])


def block(item):
    return ["【表格结构】\n" + item[1]]


TOP = "采集位置 甲 乙 丙"
REST = "清晨读数 11 14 18"
SHORT = table(TOP, REST)
OTHER = table("采集月份 一 二 三", "平均降水 7 5 6")
ECHO = "复述 " + SHORT[0]


def matches(fn, sources, pages, expected):
    original = deepcopy((sources, pages))
    result = fn(sources, pages)
    assert (sources, pages) == original
    assert result == expected, (result, expected)


class PageRivals(unittest.TestCase):
    def test_split_with_footer_and_header_competes_with_paraphrase(self):
        pages = [TOP + " 页尾", "页首 " + REST, OTHER[0], ECHO]
        matches(sut._table_blocks, [SHORT, OTHER], pages, {3: block(OTHER)})

    def test_scattered_reverse_words_are_not_another_ordered_anchor(self):
        pages = ["云层 东南 中午", "另页实证", "题注 中午 已见 东南 的 云层"]
        for labels in [("云层 东南 中午",), ("云层", "东南", "中午")]:
            with self.subTest(labels=labels):
                slides = [(labels, ["云图"]), (("另页实证",), ["附图"]), (("题注",), ["末图"])]
                matches(sut._slide_blocks, slides, pages, {1: ["云图"], 2: ["附图"], 3: ["末图"]})

    def test_all_internal_cuts_and_empty_pages(self):
        words = "位置说明 前 后 上 中 下 观察结果 21 21 20".split()
        item = table(" ".join(words[:5]), " ".join(words[5:]))
        for cut in range(1, len(words)):
            with self.subTest(cut=cut):
                left = "栏目 " + "\t".join(words[:cut]) + " 续"
                right = "序 " + "\u3000".join(words[cut:])
                for pages in ([left, "  ", right, item[0]], [item[0], left, right]):
                    matches(sut._table_blocks, [item], pages, {})

    def test_prefix_or_suffix_cannot_reuse_the_only_whole_match(self):
        for pages in ([TOP + " 余", ECHO], ["摘要", ECHO, "前 " + REST]):
            matches(sut._table_blocks, [SHORT], pages, {2: block(SHORT)})

    def test_adjacent_page_can_hold_disjoint_rival(self):
        pages = [TOP + " 栏", "题 " + REST + " 结论 " + ECHO]
        matches(sut._table_blocks, [SHORT], pages, {})
        pages = [ECHO + " 结论 " + TOP + " 栏", "题 " + REST]
        matches(sut._table_blocks, [SHORT], pages, {})

    def test_partial_and_reversed_fragments_are_insufficient(self):
        for left, right in [(TOP, REST + "0"), (REST, TOP), ("前" + TOP, REST), (TOP, "清晨读数 11 18 14")]:
            matches(sut._table_blocks, [SHORT], [left + " 余", "题 " + right, ECHO], {3: block(SHORT)})

    def test_intervening_content_breaks_adjacency(self):
        pages = [TOP + " 余", OTHER[0], "题 " + REST, ECHO]
        matches(sut._table_blocks, [SHORT, OTHER], pages, {2: block(OTHER), 4: block(SHORT)})

    def test_multiplicity_matters_on_both_sides(self):
        item = table("观测月度 早 晚", "读数范围 8 8")
        incomplete = ["观测月度 早 晚 新", "页 读数范围 8", item[0]]
        matches(sut._table_blocks, [item], incomplete, {3: block(item)})
        complete = ["观测月度 早 晚 新", "页 读数范围 8 8", item[0]]
        matches(sut._table_blocks, [item], complete, {})

    def test_ordered_rival_can_still_block_another_page(self):
        slides = [(("低云", "高云"), ["图"]), (("观测",), ["另图"])]
        matches(sut._slide_blocks, slides, ["低云 高云", "观测 低云 与 高云"], {})

    def test_disconnected_terms_do_not_match_one_phrase(self):
        slides = [(("低云 高云",), ["图"]), (("观测",), ["另图"])]
        matches(sut._slide_blocks, slides, ["低云 高云", "观测 低云 与 高云"], {1: ["图"], 2: ["另图"]})

    def test_unordered_source_tie_still_blocks(self):
        slides = [(("一月", "观察"), ["图"]), (("观察 一月",), [])]
        matches(sut._slide_blocks, slides, ["一月 观察", "无关"], {})

    def test_overlapping_and_repeated_anchors_need_independent_words(self):
        slides = [(("林地 水面", "水面"), ["图"]), (("观测",), ["另图"])]
        pages = ["林地 水面 水面", "观测 水面 林地 水面"]
        matches(sut._slide_blocks, slides, pages, {1: ["图"], 2: ["另图"]})
        matches(sut._slide_blocks, slides, [pages[0], "观测 林地 水面 水面"], {})
