"""Round-trip Markdown notes through both existing entry points."""

import json
import re

import pytest
from fastapi.testclient import TestClient

import main
import notes_store as store
import tutor_agent


@pytest.fixture
def api(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "_ROOT", tmp_path)
    monkeypatch.setattr(store, "_NOTES_DIR", tmp_path / "notes")
    monkeypatch.setattr(store, "personal_site", lambda: True)
    monkeypatch.setattr(main.auth, "user_from_request", lambda request: {"id": 1, "username": "a"})
    return TestClient(main.app, headers={"X-FinRAG-Account": "a"})


def submit(api, via, title, body, doc, source):
    if via == "user":
        data = {"title": title, "body": body, "source": source, "doc_id": doc}
        response = api.post("/notes", json=data)
        assert response.status_code == 200
        return response.json()["note"]
    saved = []
    tools = tutor_agent._make_tools(doc, [], saved)
    write = next(t for t in tools if t.name == "save_note")
    message = write.invoke({"title": title, "body": body})
    receipt, = saved
    assert receipt["id"] in message
    return receipt


def shorten(s):
    return s[:160] + ("…" if len(s) > 160 else "")


def verify(api, note, title, body, doc, source):
    row, = api.get("/notes").json()["notes"]
    detail = api.get("/notes/" + note["id"]).json()["note"]
    for key in ("id", "title", "created", "source", "doc_id", "path"):
        assert note[key] == row[key] == detail[key]
    assert note["title"] == (title.strip() or "未命名笔记")
    assert note["doc_id"] == (doc.strip() or None)
    assert note["source"] == source
    assert detail["body"] == body.strip()
    assert note["preview"] == shorten(body.strip())
    assert row["preview"] == shorten(re.sub(r"\r\n?|\n", " ", body.strip()))
    path = store.notes_dir() / (note["id"] + ".md")
    raw = path.read_bytes()
    fields, sep, markdown = raw.partition(b"\n---\n\n")
    assert sep
    assert markdown == body.strip().encode("utf-8") + b"\n"
    lines = fields.decode("utf-8").splitlines()
    assert lines[:2] == ["---", "note_format: 2"]
    expected = {key: note[key] for key in ("title", "created", "source", "doc_id") if note[key] is not None}
    assert len(lines) == 2 + len(expected)
    decoded = {}
    for line in lines[2:]:
        key, value = line.split(": ", 1)
        decoded[key] = json.loads(value)
    assert decoded == expected
    assert path.read_bytes() == raw


@pytest.mark.parametrize("via", ["user", "tutor"])
@pytest.mark.parametrize("title", [
    "收入\n成本",
    "第一节\n---\n第二节",
    "段落\r\n\r\nsource: 乙\rcreated: 旧\n---\n终",
    "另题\r---\rdoc_id: 书号\rtitle: 名称",
    "甲🧭e\u0301\u0085丙\u2028丁\u2029戊",
    r"""'他写"这本书"和\\、\n、\t'""",
    "  \t\n ",
    "---",
])
def test_title_fields(api, via, title):
    text = "正文0\n尾🧭e\u0301"
    note = submit(api, via, title, text, "甲卷", via)
    verify(api, note, title, text, "甲卷", via)


@pytest.mark.parametrize("via", ["user", "tutor"])
@pytest.mark.parametrize("line_end", ["\n", "\r\n", "\r"])
def test_markdown_lines(api, via, line_end):
    body = line_end.join([" 首行", "", "---", "title: 正文", "🧭e\u0301", "尾 "])
    note = submit(api, via, "多行", body, "甲卷", via)
    verify(api, note, "多行", body, "甲卷", via)


@pytest.mark.parametrize("via", ["user", "tutor"])
def test_adjacent_fields(api, via):
    title = "标题\n---\ncreated: 别处\nsource: 书\n标题"
    doc = "卷一\r\n---\nsource: 读者\rtitle: 号\n---\n🧭e\u0301\\n"
    src = "读者\ncreated: 伪\n---\n\n正文\r\ndoc_id: '乙卷'" if via == "user" else via
    body = "甲" * 159 + "\r\n乙\r丙\n---\n\n尾"
    note = submit(api, via, title, body, doc, src)
    verify(api, note, title, body, doc, src)


def test_omitted_doc_and_control_characters(api):
    title = "标题\x00\x07\x1f\n尾"
    body = "\n  ---\n\n---\r\n正文\r\n---\n  "
    note = submit(api, "user", title, body, "", "user")
    verify(api, note, title, body, "", "user")


@pytest.mark.parametrize("platform_eol", ["\n", "\r\n"])
@pytest.mark.parametrize(("old", "expected"), [
    ('"目录\\new\\title"', "目录\\new\\title"),
    ("'第一节\n---\n第二节'", "第一节\n---\n第二节"),
    ("'甲''乙\nsource: 仍是标题\n丙'", "甲'乙\nsource: 仍是标题\n丙"),
    ('"收入\n---\n成本"', "收入\n---\n成本"),
    ("'🧭e\u0301\u2028旧标题'", "🧭e\u0301\u2028旧标题"),
])
def test_legacy_markdown_is_read_only(api, platform_eol, old, expected):
    body = "开头\r\n---\n\n换行\r尾"
    header = f'---\ntitle: {old}\ncreated: 以前\nsource: tutor\ndoc_id: "卷\\t"\n---\n\n'
    raw = (header + body + "\n").replace("\n", platform_eol).encode()
    path = store.notes_dir() / "legacy_.md"
    path.write_bytes(raw)
    detail = api.get("/notes/legacy_").json()["note"]
    row, = api.get("/notes").json()["notes"]
    for item in (detail, row):
        assert item["title"] == expected
        assert item["created"] == "以前"
        assert item["source"] == "tutor"
        assert item["doc_id"] == "卷\\t"
    assert detail["body"] == body
    assert path.read_bytes() == raw


@pytest.mark.parametrize("via", ["user", "tutor"])
def test_report_failure_after_publication_never_retries(api, via, monkeypatch):
    original = store._publish
    published = []
    attempts = []

    def lost_receipt(tmp, target):
        attempts.append(target)
        original(tmp, target)
        published.append(target)
        raise OSError("synthetic after publish")

    monkeypatch.setattr(store, "_publish", lost_receipt)
    title, body = "甲\n---\n乙", "一\r\n二"
    if via == "user":
        response = api.post("/notes", json={"title": title, "body": body, "doc_id": "书"})
        assert response.status_code == 500
        assert_unconfirmed_response(response)
    else:
        with pytest.raises(InterruptedError) as issue:
            submit(api, via, title, body, "书", via)
        assert_unconfirmed_tool(issue.value)
    path, = published
    assert attempts == [path]
    assert list(store.notes_dir().glob("*.md")) == [path]
    row, = store.list_notes()
    assert row["id"] == path.stem
    assert row["title"] == title
    assert store.get_note(path.stem)["body"] == body


def assert_unconfirmed_response(response):
    assert response.status_code == 500
    data = response.json()
    assert data["ok"] is False
    assert data == {
        "ok": False, "status": "unconfirmed",
        "error": "笔记保存未确认，请先查看笔记列表，避免重复保存。",
    }


def assert_unconfirmed_tool(error):
    assert type(error) is InterruptedError
    assert error.args == ("Note save interrupted. 笔记保存未确认，请先查看笔记列表，避免重复保存。",)
    assert error.filename is None
    assert error.__context__ is None


@pytest.mark.usefixtures("api")
def test_storage_preserves_publication_fault(monkeypatch):
    original = store._publish
    failure = OSError("synthetic after publish")
    published = []

    def lost_receipt(tmp, target):
        original(tmp, target)
        published.append(target)
        raise failure

    monkeypatch.setattr(store, "_publish", lost_receipt)
    title, body = "甲\n---\n乙", "一\r\n二"
    with pytest.raises(OSError, match="^synthetic after publish$") as issue:
        store.save_note(title, body, doc_id="书", source="tutor")
    assert issue.value is failure
    path, = published
    assert list(store.notes_dir().glob("*.md")) == [path]
    assert store.get_note(path.stem)["body"] == body


@pytest.mark.parametrize("via", ["user", "tutor"])
@pytest.mark.parametrize("published", [False, True])
def test_publication_error_with_private_path(api, via, monkeypatch, published):
    original = store._publish
    attempts = []
    visible = []

    def interrupt(tmp, target):
        attempts.append(target)
        if published:
            original(tmp, target)
            visible.append((target, target.read_bytes()))
        raise OSError(5, "private publication fault", str(target))

    monkeypatch.setattr(store, "_publish", interrupt)
    title, body = "甲\n---\n乙", "一\r\n二"
    if via == "user":
        response = api.post("/notes", json={"title": title, "body": body, "doc_id": "书"})
        assert_unconfirmed_response(response)
    else:
        saved = []
        tool = next(t for t in tutor_agent._make_tools("书", [], saved) if t.name == "save_note")
        with pytest.raises(InterruptedError) as issue:
            tool.invoke({"title": title, "body": body})
        assert_unconfirmed_tool(issue.value)
        assert saved == []
    target, = attempts
    assert len(visible) == int(published)
    assert list(store.notes_dir().glob("*.md")) == ([target] if published else [])
    assert [row["id"] for row in store.list_notes()] == ([target.stem] if published else [])
    if published:
        item = store.get_note(target.stem)
        assert item["title"] == title
        assert item["body"] == body
        assert item["doc_id"] == "书"
        assert item["source"] == via
        assert visible == [(target, target.read_bytes())]
