"""Preserve each acknowledged Markdown note under collisions and concurrent reads."""

import os
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from threading import Barrier, Event
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

import main
import notes_store as store
import tutor_agent
from routers import notes


class FixedTime(datetime):
    @classmethod
    def now(cls, tz=None):
        value = cls(2030, 1, 2, 3, 4, 5, tzinfo=UTC)
        return value.astimezone(tz) if tz else value.replace(tzinfo=None)


@pytest.fixture(autouse=True)
def directory(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "_ROOT", tmp_path)
    monkeypatch.setattr(store, "_NOTES_DIR", tmp_path / "notes")
    monkeypatch.setattr(store, "datetime", FixedTime)
    return store.notes_dir()


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setattr(store, "personal_site", lambda: True)

    def identity(request):
        name = request.headers.get("x-test-reader")
        return {"id": 1 if name == "alpha" else 2, "username": name} if name else None

    monkeypatch.setattr(main.auth, "user_from_request", identity)
    return TestClient(main.app, headers={"x-test-reader": "alpha", "X-FinRAG-Account": "alpha"})


def save(client, source, title, body, book):
    if source == "user":
        assert notes.save_note is store.save_note
        response = client.post("/notes", json={"title": title, "body": body, "doc_id": book})
        assert response.status_code == 200
        result = response.json()
        assert result["ok"] is True
        return result["note"]

    assert tutor_agent.persist_note is store.save_note
    saved = []
    owner_id = 2 if client.headers["x-test-reader"] == "beta" else 1
    tools = tutor_agent._make_tools(book, [], saved, owner_id=owner_id)
    write = next(t for t in tools if t.name == "save_note")
    message = write.invoke({"title": title, "body": body})
    note, = saved
    assert note["id"] in message
    return note


def assert_stored(directory, records, owner_id=None):
    listing = store.list_notes(limit=200, owner_id=owner_id)
    assert len(listing) == len(records), f"accepted={len(records)} visible={len(listing)}"
    assert len({n["id"] for n, _ in records}) == len(records)
    assert {p.stem for p in directory.glob("*.md")} == {n["id"] for n, _ in records}
    for receipt, body in records:
        listed = next(row for row in listing if row["id"] == receipt["id"])
        detail = store.get_note(receipt["id"], owner_id=owner_id)
        for key in ("id", "path", "title", "doc_id", "created", "source"):
            assert receipt[key] == listed[key] == detail[key]
        assert detail["body"] == body
        assert listed["preview"].startswith(body.replace("\n", " ")[:160])
        path = store._ROOT / receipt["path"]
        assert path.parent == directory
        assert path.read_text(encoding="utf-8").endswith("\n\n" + body + "\n")


@pytest.mark.parametrize("source", ["user", "tutor"])
@pytest.mark.parametrize(("first", "second"), [
    ("同名", "同名"),
    ("甲/乙", "甲:乙"),
    ("卷" * 80 + "甲", "卷" * 80 + "乙"),
    (" \t ", ""),
    ("中文🧭e\u0301", "中文🧭e\u0301"),
    (r"..\一/*?<>|", "../一:"),
    ('路径/含"双引号"和\'单引号\'', '路径:含"双引号"和\'单引号\''),
], ids=["same", "cleaned", "prefix", "blank", "unicode", "paths", "quoted"])
def test_frozen_titles(client, directory, source, first, second):
    a = save(client, source, first, "第一份\n🧭原文", "一卷")
    original = directory.parent / a["path"]
    before = original.read_bytes()
    b = save(client, source, second, "另一份\ne\u0301", "一卷")
    assert a["created"] == b["created"]
    assert_stored(directory, [(a, "第一份\n🧭原文"), (b, "另一份\ne\u0301")])
    assert original.read_bytes() == before
    assert a["title"] == (first.strip() or "未命名笔记")
    assert b["title"] == (second.strip() or "未命名笔记")
    assert a["source"] == b["source"] == source
    assert {n["id"] for n in client.get("/notes").json()["notes"]} == {a["id"], b["id"]}
    assert client.get("/notes/" + a["id"]).json()["note"]["body"] == "第一份\n🧭原文"
    tools = tutor_agent._make_tools("一卷", [], [])
    summary = next(t for t in tools if t.name == "list_notes").invoke({})
    assert all(n["id"] in summary for n in (a, b))


def test_two_readers_keep_account_checks_and_book_labels(client, directory):
    assert TestClient(main.app).get("/notes").status_code == 401
    denied = client.post("/notes", json={"body": "拒绝"}, headers={"X-FinRAG-Account": "beta"})
    assert denied.status_code == 409
    assert denied.headers["X-FinRAG-Account-Changed"] == "1"
    assert not store.list_notes()
    a = save(client, "user", "随书摘记", "摘录一", "一卷")
    client.headers.update({"x-test-reader": "beta", "X-FinRAG-Account": "beta"})
    b = save(client, "user", "随书摘记", "摘录二", "二卷")
    c = save(client, "tutor", "随书摘记", "摘录三", "二卷")
    assert [n["doc_id"] for n in (a, b, c)] == ["一卷", "二卷", "二卷"]
    assert_stored(directory, [(a, "摘录一")], owner_id=1)
    assert_stored(directory / "reader-2", [(b, "摘录二"), (c, "摘录三")], owner_id=2)
    assert client.get("/notes/" + a["id"]).status_code == 404
    assert {n["id"] for n in client.get("/notes").json()["notes"]} == {b["id"], c["id"]}


def test_legacy_ids_remain_exact(directory):
    # Keep the 79-character title and fit the suffix plus .md in 255 UTF-8 bytes.
    stem = "20231231_235959_" + "旧" * 78 + "a"
    originals = {}
    for suffix in ("", "_", "."):
        name = stem + suffix
        data = f'---\ntitle: "旧题"\nsource: tutor\ndoc_id: "一卷"\n---\n\n正文{suffix}\n'.encode()
        with (directory / (name + ".md")).open("xb") as stream:
            stream.write(data)
        originals[name] = data
    store.save_note("旧题", "另记")
    assert len(store.list_notes()) == 4
    for name, data in originals.items():
        note = store.get_note(name)
        assert note["id"] == name
        assert note["body"] == "正文" + name[len(stem):]
        assert (directory / (name + ".md")).read_bytes() == data


def test_concurrent_writers(directory):
    count = 16
    start = Barrier(count, timeout=15)

    def write(i):
        body = f"第{i}份\n" + "🧭e\u0301" * 3200 + str(i)
        start.wait()
        return store.save_note("并发", body, doc_id=f"卷{i % 2}"), body

    with ThreadPoolExecutor(max_workers=count) as pool:
        receipts = list(pool.map(write, range(count)))
    assert_stored(directory, receipts)


@pytest.mark.parametrize("primitive", ["native", "hardlink"])
def test_id_collision_retries_without_mutating_winner(directory, monkeypatch, primitive):
    if primitive == "hardlink":
        monkeypatch.setattr(store, "_publish", os.link)
    first, second = uuid4(), uuid4()
    ids = iter((first, first, second))
    monkeypatch.setattr(store, "uuid4", lambda: next(ids))
    a = store.save_note("甲", "保留")
    path = directory.parent / a["path"]
    before = path.read_bytes()
    b = store.save_note("乙", "重试")
    assert a["id"] == first.hex
    assert b["id"] == second.hex
    assert path.read_bytes() == before
    assert_stored(directory, [(a, "保留"), (b, "重试")])


def test_repeated_id_failure_is_bounded(directory, monkeypatch):
    fixed = uuid4()
    ids = iter([fixed] * 128)
    monkeypatch.setattr(store, "uuid4", lambda: next(ids))
    saved = store.save_note("原题", "唯一")
    with pytest.raises(FileExistsError):
        store.save_note("重号", "不可替代")
    assert_stored(directory, [(saved, "唯一")])


@pytest.mark.parametrize("phase", ["write", "flush", "publish"])
@pytest.mark.parametrize("source", ["user", "tutor"])
def test_failure_preserves_prior_notes(directory, client, monkeypatch, phase, source):
    original = save(client, source, "保存", "完整", "卷一")
    path = directory.parent / original["path"]
    before = path.read_bytes()

    def interrupt(*args):
        if phase == "write":
            file, data = args
            file.write(data[:len(data) // 2])
            file.flush()
        assert_stored(directory, [(original, "完整")])
        raise OSError("interrupted")

    hook = {"write": "_write_pending", "flush": "fsync", "publish": "_publish"}
    monkeypatch.setattr(store, hook[phase], interrupt)
    if source == "user":
        failed = client.post("/notes", json={"title": "保存", "body": "中途失败"})
        assert failed.status_code == 500
        assert failed.json()["ok"] is False
    else:
        saved = []
        tools = tutor_agent._make_tools("卷二", [], saved)
        with pytest.raises(OSError, match="interrupted"):
            next(t for t in tools if t.name == "save_note").invoke({"title": "保存", "body": "中途失败"})
        assert not saved
    assert_stored(directory, [(original, "完整")])
    assert path.read_bytes() == before


def test_complete_write_is_hidden_until_publication(directory, monkeypatch):
    entered, resume = Event(), Event()
    publish = store._publish
    identifier = uuid4()
    monkeypatch.setattr(store, "uuid4", lambda: identifier)

    def pause(src, dst):
        entered.set()
        assert resume.wait(10)
        publish(src, dst)

    monkeypatch.setattr(store, "_publish", pause)
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(store.save_note, "标题", "前段\n后段")
        try:
            assert entered.wait(10)
            assert not store.list_notes()
            with pytest.raises(KeyError):
                store.get_note(identifier.hex)
        finally:
            resume.set()
        assert_stored(directory, [(future.result(), "前段\n后段")])
