"""Byte fixtures and visibility through both readers, without migrating any note."""

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import main
import notes_store as store
import tutor_agent

_CREATED = "2031-07-08T09:10:11+00:00"
_BODY = 'source: "user"\ndoc_id: "另一册"\n---\n\n\n末段'
_V2 = (
    '---\nnote_format: 2\ntitle: "记录"\n'
    f'created: "{_CREATED}"\nsource: "tutor"\ndoc_id: "一册"\n---\n\n'
)


@pytest.fixture
def api(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "_ROOT", tmp_path)
    monkeypatch.setattr(store, "_NOTES_DIR", tmp_path / "notes")
    monkeypatch.setattr(store, "personal_site", lambda: True)
    monkeypatch.setattr(main.auth, "user_from_request", lambda request: {"id": 1, "username": "a"})
    client = TestClient(main.app, headers={"X-FinRAG-Account": "a"}, raise_server_exceptions=False)
    yield client
    client.close()


def tutor_list():
    tools = tutor_agent._make_tools("一册", [], [])
    return next(t for t in tools if t.name == "list_notes").invoke({})


def install(name, data):
    path = store.notes_dir() / (name + ".md")
    with path.open("xb") as stream:
        assert stream.write(data) == len(data)
    assert path.read_bytes() == data
    return path


def visible(api, path, title, doc, body, source="tutor"):
    result = api.get("/notes/" + path.stem)
    assert result.status_code == 200
    detail = result.json()["note"]
    row, = api.get("/notes").json()["notes"]
    for n in (detail, row):
        assert n["id"] == path.stem
        assert (n["title"], n["doc_id"], n["source"]) == (title, doc, source)
    assert detail["body"] == body
    assert row["preview"] == body.replace("\r\n", "\n").replace("\r", "\n").replace("\n", " ")
    assert f"{path.stem} · {title} · " in tutor_list()


def isolated(api, data):
    good = store.save_note("保留", "完整", source="tutor", doc_id="一册")
    bad = install("broken", data)
    listing = api.get("/notes")
    detail = api.get("/notes/broken")
    assert listing.status_code == 200
    assert [x["id"] for x in listing.json()["notes"]] == [good["id"]]
    assert detail.status_code == 404
    assert detail.json()["ok"] is False
    assert "note" not in detail.json()
    lines = tutor_list()
    assert good["id"] in lines
    assert "broken" not in lines
    assert api.get("/notes/" + good["id"]).json()["note"]["body"] == "完整"
    assert bad.read_bytes() == data


@pytest.mark.parametrize("body", [_BODY, 'doc_id: "别册"\n\n---\n结尾', "---\n\n\nsource: user\n---"])
@pytest.mark.parametrize("via", ["user", "tutor"])
def test_new_records_keep_body_out_of_the_header(api, body, via):
    if via == "tutor":
        saved = []
        tool = next(t for t in tutor_agent._make_tools("一册", [], saved) if t.name == "save_note")
        tool.invoke({"title": "记录", "body": body})
        note, = saved
    else:
        response = api.post("/notes", json={"title": "记录", "body": body, "doc_id": "一册"})
        note = response.json()["note"]
    raw = _V2.replace(_CREATED, note["created"]).replace('"tutor"', f'"{via}"') + body + "\n"
    path = store.notes_dir() / (note["id"] + ".md")
    assert path.read_bytes() == raw.encode()
    visible(api, path, "记录", "一册", body, via)
    assert path.read_bytes() == raw.encode()


@pytest.mark.parametrize("title", ['"题\n---\nsource: user\n末"', "'题''一\n---\nsource: user\n末'"])
@pytest.mark.parametrize("doc", [
    "卷一\nsource: user\n卷二",
    '卷一\nsource: "user"\n---\ndoc_id: "另一册"\n卷二',
    "卷一\n---\n卷二",
    "卷一\n\ndoc_id: 乙\ncreated: 另\nnote_format: 9\n🧭e\u0301",
    "卷一\r\n卷二\r卷三",
    r"卷\title\n",
    '引用"号\\尾',
])
@pytest.mark.parametrize("eol", ["\n", "\r\n"])
def test_original_quoted_ranges(api, title, doc, eol):
    head = f'---\ntitle: {title}\ncreated: {_CREATED}\nsource: tutor\ndoc_id: "{doc}"\n---\n\n'
    data = (head + _BODY + "\n").replace("\n", eol).encode()
    path = install("earlier_", data)
    visible(api, path, title[1:-1].replace("''", "'"), doc, _BODY)
    assert path.read_bytes() == data


@pytest.mark.parametrize("header", [
    "title: 读书札记\nsource: tutor\ndoc_id: 一册",
    'title: 读书札记\nsource: "tutor"\ndoc_id: "一册"',
    "title: '读书札记'\ncreated: 旧时\nsource: tutor\ndoc_id: '一册'",
])
def test_old_explicit_manual_header(api, header):
    data = f"---\n{header}\n---\n正文\n\n---\n尾段".encode()
    path = install("manual", data)
    visible(api, path, "读书札记", "一册", "正文\n\n---\n尾段")
    assert path.read_bytes() == data


@pytest.mark.parametrize("before", ["---\n", "\n---\n\n"])
@pytest.mark.parametrize("index", [0, 1, 2])
def test_every_boundary_dash(api, before, index):
    offset = _V2.index(before) + before.index("-") + index
    isolated(api, (_V2[:offset] + _V2[offset + 1:] + _BODY + "\n").encode())


@pytest.mark.parametrize("index", range(7))
@pytest.mark.parametrize("change", ["missing", "duplicate", "truncated"])
def test_header_line_integrity(api, index, change):
    lines = _V2.splitlines()
    line = lines[index]
    position = sum(len(value) + 1 for value in lines[:index])
    if change == "truncated":
        data = _V2[:position] + line[:-1]
    else:
        if line == 'doc_id: "一册"' and change == "missing":
            raw = _V2.replace(line + "\n", "") + _BODY + "\n"
            path = install("unbound", raw.encode())
            visible(api, path, "记录", None, _BODY)
            return
        lines[index:index + 1] = [line, line] if change == "duplicate" else []
        data = "\n".join([*lines, _BODY, ""])
    isolated(api, data.encode())


@pytest.mark.parametrize(("before", "after"), [
    ("note_format: 2", "note_format: 21"),
    ("note_format: 2", "note_format: 2 extra"),
    ("note_format: 2", "note_format: 1"),
    ("note_format: 2", "note_forma: 2"),
    ('"记录"', '"未闭合'),
    ('"记录"', '"标题" "再一条"'),
    ('"记录"', '"\\ud800"'),
    ('"记录"', '"甲\u2028乙"'),
    ('"记录"', '""'),
    (f'"{_CREATED}"', "42"),
    (f'"{_CREATED}"', '"无时间"'),
    ('"tutor"', "null"),
    ('"tutor"', "user"),
    ('"tutor"', '""'),
    ('"tutor"', '["user"]'),
    ('"tutor"', '"\\q"'),
    ('"一册"', "false"),
    ('"一册"', '{"k": 1}'),
    ('"一册"', '"一册"\nunknown: "x"'),
    ('"一册"', '"破损\n书名"'),
    ('"一册"', '"一册"\nsource: "user"'),
    ('"一册"', '"一册"\r'),
    ("\n---\n\n", "\n---\n"),
])
def test_no_version_fallback_or_body_search(api, before, after):
    assert _V2.count(before) == 1
    isolated(api, (_V2.replace(before, after) + _BODY + "\n").encode())


@pytest.mark.parametrize("data", [
    (_V2 + "正文").encode(),
    (_V2 + "\n").encode(),
    (_V2 + "正文\n").encode() + b"\xff",
    b"\x80",
    b"",
    b"source: user\n---\n\nbody",
    b"---\ntitle: old\nsource: \n---\n\nbody",
    b"---\ntitle: 'old'\n---\n\nsource: user\n---\n",
    b"---\ntitle: 'old'\nsource: tutor\nsource: user\n---\n\nbody",
    b'---\ntitle: "old"\nsource: tutor\ndoc_id: "a"\ndoc_id: "b"\n---\n\nbody',
    b'---\ntitle: "old\nsource: tutor\n---\n\nbody',
    b'---\ntitle: "old"\nsource: tutor\ndoc_id: "missing\n---\n\nbody',
    b'---\ntitle: "old"\nsource: tutor\ndoc_id: "missing\n---\n\nsource: "user"\n---\n\nbody',
    b'---\ntitle: "old"\nsource: tutor\n--\n\nsource: user\n---\n\nbody',
    b'---\ntitle: "old"\nsource: tutor\nnote_format: 2\n---\n\nbody',
])
def test_unreadable_file_is_local(api, data):
    isolated(api, data)


@pytest.mark.parametrize("title", ['"相同标题"', "'相同标题'"])
@pytest.mark.parametrize("eol", ["\r\n", "\n"])
def test_identical_legacy_records_are_not_guessed(api, title, eol):
    def legacy(doc, body):
        raw = f'---\ntitle: {title}\ncreated: {_CREATED}\nsource: tutor\ndoc_id: "{doc}"\n---\n\n{body}\n'
        return raw.replace("\n", eol).encode()

    data = legacy('卷一"\n---\n\n前文', "尾文")
    assert data == legacy("卷一", '前文"\n---\n\n尾文')
    isolated(api, data)


def test_bad_file_does_not_take_a_visible_slot(api):
    good = store.save_note("正常", "正文")
    install("broken", b"\xff")
    rows = api.get("/notes?limit=1")
    assert rows.status_code == 200
    assert [n["id"] for n in rows.json()["notes"]] == [good["id"]]


@pytest.mark.parametrize("operation", ["iterdir", "read_bytes"])
def test_system_failure_is_not_an_empty_list(api, monkeypatch, operation):
    store.save_note("正常", "正文")

    def unavailable(path):
        raise PermissionError("not readable")

    monkeypatch.setattr(Path, operation, unavailable)
    with pytest.raises(PermissionError, match="not readable"):
        store.list_notes()
    with pytest.raises(PermissionError, match="not readable"):
        tutor_list()
