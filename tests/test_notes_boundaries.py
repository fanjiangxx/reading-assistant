"""Isolation of legacy disk records. These tests never invoke a live note route."""

import pytest

import notes_store as store

_CREATED = "2031-07-08T09:10:11+00:00"
_END = '"\n---\n\n'


def header(title, source="tutor"):
    return f"---\ntitle: {title}\ncreated: {_CREATED}\nsource: {source}\n"


@pytest.mark.parametrize("title", ['"旧记录"', "'旧''记录'"])
@pytest.mark.parametrize("eol", ["\n", "\r\n"])
@pytest.mark.parametrize(("doc", "body"), [
    ("甲卷", '## 英寸\n\n英寸符号为 "\n---\n\n## 毫米'),
    ("甲卷", '示例\n\n"\n---\n\n尾文'),
    ('卷"上\n下"册', "正文"),
    ('卷"上"\n---\n下册', "正文"),
    ('卷"上\r\n---\r下册', '段\u3000"\n---\n\n行\r\n跨\n行'),
])
def test_unique_cut_round_trip(title, eol, doc, body):
    text = header(title) + 'doc_id: "' + doc + _END + body + "\n"
    meta, actual = store._read_legacy(text.replace("\n", eol))
    assert meta == dict(title=title[1:-1].replace("''", "'"), doc_id=doc, source="tutor", created=_CREATED)
    assert actual == body


@pytest.mark.parametrize("source", ["tutor", "user", '"tutor"', "'agent'"])
def test_title_consumed_before_source(source):
    name = f'上\nsource: {source}\ndoc_id: "内"\n---\n\n下'
    raw = header("'" + name.replace("'", "''") + "'", source) + 'doc_id: "甲"\n---\n\n乙\n'
    meta, body = store._read_legacy(raw)
    assert (meta["title"], meta["source"], meta["doc_id"], body) == (name, source, "甲", "乙")


@pytest.mark.parametrize("title", ["", " ", " 前", "后\t", "\n首尾\n", "\r", "题\n---\nsource: tutor"])
def test_double_quote_removal_can_leave_empty_or_untrimmed_disk_title(tmp_path, monkeypatch, title):
    monkeypatch.setattr(store, "_ROOT", tmp_path)
    path = tmp_path / "earlier.md"
    raw = header(f'"{title}"') + '---\n\n首"\n---\n\n尾\n'
    path.write_bytes(raw.encode())
    meta, body = store._read_note(path)
    assert (meta["title"], meta["doc_id"], body) == (title, None, '首"\n---\n\n尾')
    assert path.read_bytes() == raw.encode()


@pytest.mark.parametrize("suffix", [
    'doc_id: "甲"\n---\n\n首"\n---\n\n尾\n',
    'doc_id: "甲 "\n---\n\n正文\n',
    'doc_id: "\u3000甲"\n---\n\n正文\n',
    'doc_id: "甲"\n---\n正文\n',
    'doc_id: "甲"\n---\n\n正文\n\n',
    'doc_id: ""\n---\n\n正文\n',
    '---\n\n 正文\n',
    '---\n\n正文\u3000\n',
    '---\n正文\n',
    '---\n\n正文',
    '---\n\n\n',
])
def test_machine_cannot_fall_back_to_handwritten(suffix):
    with pytest.raises(ValueError, match=r"^$"):
        store._read_legacy(header("'标题'") + suffix)


@pytest.mark.parametrize("broken", [
    header('"题"').replace("\n", "\r\n") + "---\r\n\r\n首\n尾\r\n",
    header("' 题'") + "---\n\n尾\n",
    header("''") + "---\n\n尾\n",
    header('"题"').replace("+00:00", "") + "---\n\n尾\n",
    header('"题"').replace("07-08", "02-30") + "---\n\n尾\n",
    header('"题"').replace("T09", " 09") + "---\n\n尾\n",
    header('"题"').replace("source: tutor", "source: ") + "---\n\n尾\n",
])
def test_invalid_disk_prefix(broken):
    with pytest.raises(ValueError, match=r"^$|^day "):
        store._read_legacy(broken)


class CountedText(str):
    sliced = 0

    def __init__(self, value):
        self.cuts = []

    def find(self, sub, start=0, *args):
        index = super().find(sub, start, *args)
        if sub == _END and index >= 0:
            if self.cuts:
                assert start > self.cuts[-1]
            self.cuts.append(index)
        return index

    def __getitem__(self, key):
        value = super().__getitem__(key)
        if isinstance(key, slice):
            self.sliced += len(value)
        return value


@pytest.mark.parametrize("size", [1024, 2048, 4096])
def test_linear_boundary_search(size):
    body = "首" + ('x "\n---\n\n甲' * size) + "尾"
    raw = CountedText(header("'题'") + 'doc_id: "甲' + _END + body + "\n")
    meta, actual = store._read_legacy(raw)
    assert (meta["doc_id"], actual) == ("甲", body)
    assert len(raw.cuts) == size + 1
    assert raw.sliced <= 2 * len(raw)
