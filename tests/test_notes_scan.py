"""Storage-only progress. Keep the HTTP and tool projections on their original contracts."""

from pathlib import Path
from stat import S_IFLNK
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

import main
import notes_store as store
import tutor_agent


@pytest.fixture
def directory(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "_ROOT", tmp_path)
    monkeypatch.setattr(store, "_NOTES_DIR", tmp_path)
    return tmp_path


def install(root, *order):
    for name in order:
        if name.startswith("bad"):
            raw = b"private-content\xff"
        else:
            fields = dict(title=name, created="2031-07-08T09:10:11+00:00", source="user")
            raw = store._markdown(fields, "首\r\n行\n末").encode()
        (root / f"{name}.md").write_bytes(raw)


def by_order(monkeypatch, directory, order):
    original = Path.stat

    def ordered(path, *args, **kwargs):
        info = original(path, *args, **kwargs)
        if path.parent == directory and path.stem in order:
            return SimpleNamespace(st_mode=info.st_mode, st_mtime=len(order) - order.index(path.stem))
        return info

    monkeypatch.setattr(Path, "stat", ordered)


@pytest.mark.parametrize(("order", "limit", "want", "skipped", "complete", "read"), [
    ([], 1, [], 0, True, 0),
    (["bad1", "bad2"], 1, [], 2, True, 2),
    (["first"], 1, ["first"], 0, True, 1),
    (["bad1", "first"], 1, ["first"], 1, True, 2),
    (["first", "bad1"], 1, ["first"], 0, False, 1),
    (["first", "bad1"], 2, ["first"], 1, True, 2),
    (["bad1", "bad2", "first", "bad3", "second"], 1, ["first"], 2, False, 3),
    (["bad1", "bad2", "first", "bad3", "second"], 2, ["first", "second"], 3, True, 5),
    (["bad1", "first", "second"], 0, ["first"], 1, False, 2),
])
def test_only_examined_regular_notes_count(directory, monkeypatch, order, limit, want, skipped, complete, read):
    (directory / "directory.md").mkdir()
    (directory / "pending.part").write_bytes(b"pending")
    (directory / "other.txt").write_bytes(b"other")
    install(directory, *order)
    original_list, original_read = Path.iterdir, Path.read_bytes
    operations = []

    def listing(root):
        if root == directory:
            operations.append("list")
        return original_list(root)

    def reading(path):
        if path.parent == directory:
            operations.append(path.stem)
        return original_read(path)

    with monkeypatch.context() as m:
        by_order(m, directory, order)
        m.setattr(Path, "iterdir", listing)
        m.setattr(Path, "read_bytes", reading)
        result = store.scan_notes(limit)
        assert operations == ["list", *order[:read]]
        operations.clear()
        assert store.list_notes(limit) == result["notes"]
        assert operations == ["list", *order[:read]]
    assert set(result) == {"notes", "skipped", "complete"}
    assert [note["id"] for note in result["notes"]] == want
    assert all(n["preview"] == "首 行 末" and "body" not in n for n in result["notes"])
    assert type(result["skipped"]) is int
    assert result["skipped"] == skipped
    assert result["complete"] is complete
    assert "private-content" not in str(result)
    assert "bad" not in str(result)
    assert str(directory) not in str(result)


def test_non_regular_entry_not_followed(directory, monkeypatch):
    install(directory, "badlink")
    stat = Path.stat

    def as_link(path, *args, **kwargs):
        if path == directory / "badlink.md" and kwargs.get("follow_symlinks") is False:
            return SimpleNamespace(st_mode=S_IFLNK)
        return stat(path, *args, **kwargs)

    monkeypatch.setattr(Path, "stat", as_link)
    assert store.scan_notes() == {"notes": [], "skipped": 0, "complete": True}


@pytest.mark.parametrize("operation", ["iterdir", "stat", "read_bytes"])
@pytest.mark.parametrize("caller", ["scan_notes", "list_notes"])
@pytest.mark.parametrize("exception", [OSError, PermissionError])
def test_io_fault_aborts_without_leak_then_recovers(directory, monkeypatch, operation, caller, exception):
    order = ["first", "last"]
    install(directory, *order)
    fn = getattr(store, caller)
    original = getattr(Path, operation)
    failed = []

    def fault(path, *args, **kwargs):
        if path == (directory if operation == "iterdir" else directory / "last.md"):
            failed.append(operation)
            raise exception(5, "private-content", str(path))
        return original(path, *args, **kwargs)

    with monkeypatch.context() as m:
        if operation == "read_bytes":
            by_order(m, directory, order)
        m.setattr(Path, operation, fault)
        with pytest.raises(exception) as error:
            fn()
        assert failed == [operation]
    assert not error.value.filename
    assert str(directory) not in str(error.value)
    assert "private-content" not in str(error.value)
    assert error.value.__context__ is None
    recovered = fn()
    rows = recovered if caller == "list_notes" else recovered["notes"]
    assert sorted(n["id"] for n in rows) == order


def test_damage_not_in_details_or_tool(directory, monkeypatch):
    install(directory, "bad1", "valid")
    monkeypatch.setattr(store, "personal_site", lambda: True)
    monkeypatch.setattr(main.auth, "user_from_request", lambda request: {"id": 1, "username": "a"})
    client = TestClient(main.app)
    try:
        detail = client.get("/notes/bad1")
        listing = client.get("/notes")
    finally:
        client.close()
    assert detail.status_code == 404
    assert detail.json()["ok"] is False
    assert "note" not in detail.json()
    tool = next(t for t in tutor_agent._make_tools("一卷", [], []) if t.name == "list_notes")
    assert listing.status_code == 200
    page = listing.json()
    assert page["ok"] is True
    assert type(page["notes"]) is list
    assert type(page["skipped"]) is int
    assert page["complete"] is True
    assert page == {"ok": True, "notes": store.list_notes(), "skipped": 1, "complete": True}
    row, = listing.json()["notes"]
    assert row["id"] == "valid"
    assert tool.invoke({}) == f"已发现 1 份笔记未能读取，原件保留。\n- valid · valid · {row['created']}"
    assert detail.json() == {"ok": False, "status": "missing", "error": "这份笔记不存在或无法读取。"}
    assert "bad1" not in detail.text + listing.text
    assert "private-content" not in detail.text + listing.text
    assert (directory / "bad1.md").read_bytes() == b"private-content\xff"


_TWENTY = [f"entry{i}" for i in range(20)]


@pytest.mark.parametrize(("order", "ids", "skipped", "complete", "notice"), [
    ([], [], 0, True, "还没有笔记。"),
    (["bad1", "bad2"], [], 2, True, "已发现 2 份笔记未能读取，原件保留。"),
    (["z", "bad1", "a"], ["z", "a"], 1, True, "已发现 1 份笔记未能读取，原件保留。"),
    (_TWENTY, _TWENTY, 0, True, ""),
    ([*_TWENTY, "bad1"], _TWENTY, 0, False, "目录未扫完，仅列出已读取的笔记。"),
    (["bad1", *_TWENTY, "bad2", "last"], _TWENTY, 1, False,
     "已发现 1 份笔记未能读取，原件保留。\n目录未扫完，仅列出已读取的笔记。"),
])
def test_public_scan_progress(directory, monkeypatch, order, ids, skipped, complete, notice):
    install(directory, *order)
    original = {p: p.read_bytes() for p in directory.iterdir()}
    monkeypatch.setattr(store, "personal_site", lambda: True)
    monkeypatch.setattr(main.auth, "user_from_request", lambda request: {"id": 1, "username": "a"})
    tool = next(t for t in tutor_agent._make_tools("一卷", [], []) if t.name == "list_notes")
    with monkeypatch.context() as patch:
        by_order(patch, directory, order)
        with TestClient(main.app) as client:
            response = client.get("/notes?limit=20")
        summary = tool.invoke({})
        rows = store.list_notes(limit=20)
    assert response.status_code == 200
    page = response.json()
    assert page["ok"] is True
    assert type(page["notes"]) is list
    assert type(page["skipped"]) is int
    assert page["complete"] is complete
    assert page == {"ok": True, "notes": rows, "skipped": skipped, "complete": complete}
    created = "2031-07-08T09:10:11+00:00"
    assert rows == [
        {"id": name, "title": name, "created": created, "source": "user",
         "doc_id": None, "path": f"{name}.md", "preview": "首 行 末"}
        for name in ids
    ]
    lines = [f"- {name} · {name} · {created}" for name in ids]
    assert summary == "\n".join(([notice] if notice else []) + lines)
    assert {p: p.read_bytes() for p in directory.iterdir()} == original
