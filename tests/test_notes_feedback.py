"""Exercise both note entry points against the real scanner and exclusive publisher."""

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import main
import notes_store as store
import tutor_agent as tutor
from tests.test_notes_scan import by_order, install
from tests.test_tutor_calls import LocalModel, route


@pytest.fixture
def directory(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "_ROOT", tmp_path)
    monkeypatch.setattr(store, "_NOTES_DIR", tmp_path / "notes")
    return store.notes_dir()


@pytest.fixture
def api(directory, monkeypatch):
    monkeypatch.setattr(store, "personal_site", lambda: True)

    def identity(request):
        who = request.headers.get("reader")
        return {"username": who, "id": 1 if who == "one" else 2} if who else None

    monkeypatch.setattr(main.auth, "user_from_request", identity)
    with TestClient(main.app, headers={"reader": "one", "X-FinRAG-Account": "one"}) as client:
        yield client


def tools(saved):
    return {t.name: t for t in tutor._make_tools("原册", [], saved)}


def damage(directory, monkeypatch, names):
    install(directory, *names)
    by_order(monkeypatch, directory, names)


@pytest.mark.parametrize(
    ("names", "limit", "skipped", "complete", "ids"),
    [
        ([], 1, 0, True, []),
        (["bad1", "bad2"], 1, 2, True, []),
        (["bad1", "a", "bad2"], 1, 1, False, ["a"]),
        (["a", "bad1", "b"], 1, 0, False, ["a"]),
        (["bad1", "bad2", "a"], 1, 2, True, ["a"]),
        (["a", "bad1", "b"], 3, 1, True, ["a", "b"]),
        (["a", "b"], 0, 0, False, ["a"]),
    ],
)
def test_catalog(api, directory, monkeypatch, names, limit, skipped, complete, ids):
    damage(directory, monkeypatch, names)
    original = Path.iterdir
    visits = []

    def track(path):
        if path == directory:
            visits.append(path)
        return original(path)

    monkeypatch.setattr(Path, "iterdir", track)
    response = api.get("/notes", params={"limit": limit})
    assert response.status_code == 200
    assert visits == [directory]
    result = response.json()
    assert result["ok"] is True
    assert [row["id"] for row in result["notes"]] == ids
    assert (result["skipped"], result["complete"]) == (skipped, complete)
    assert "private-content" not in response.text
    if "bad1" in names:
        detail = api.get("/notes/bad1")
        assert detail.status_code == 404
        assert "bad1" not in detail.text
        assert "note" not in detail.json()
        assert (directory / "bad1.md").read_bytes() == b"private-content\xff"


@pytest.mark.parametrize("count", [0, 1, 20, 21])
@pytest.mark.parametrize("broken", [False, True])
def test_tool_projection(directory, monkeypatch, count, broken):
    names = (["bad-hidden"] if broken else []) + [f"n{i}" for i in range(count)]
    damage(directory, monkeypatch, names)
    visits = []
    scan = Path.iterdir

    def read(path):
        if path == directory:
            visits.append(path)
        return scan(path)

    monkeypatch.setattr(Path, "iterdir", read)
    value = tools([])["list_notes"].invoke({})
    assert visits == [directory]
    assert ("还没有笔记" in value) == (not names)
    assert ("未能读取" in value) == broken
    assert ("未扫完" in value) == (count > 20)
    assert value.count(" · ") == 2 * min(count, 20)
    assert "bad-hidden" not in value
    assert "private-content" not in value
    assert "首" not in value


@pytest.mark.parametrize("operation", ["iterdir", "stat", "read_bytes"])
@pytest.mark.parametrize("error", [PermissionError, OSError])
def test_unreadable(api, directory, monkeypatch, operation, error):
    install(directory, "entry")
    original = getattr(Path, operation)
    target = directory if operation == "iterdir" else directory / "entry.md"

    def stop(path, *args, **kwargs):
        if path == target:
            raise error(5, "DO-NOT-SHOW", str(path))
        return original(path, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(Path, operation, stop)
        listing = api.get("/notes")
        assert listing.status_code == 503
        assert listing.json()["ok"] is False
        assert "notes" not in listing.json()
        assert "DO-NOT-SHOW" not in listing.text
        if operation != "iterdir":
            detail = api.get("/notes/entry")
            assert detail.status_code == 503
            assert "DO-NOT-SHOW" not in detail.text
        with pytest.raises(error) as issue:
            tools([])["list_notes"].invoke({})
        assert "DO-NOT-SHOW" not in str(issue.value)
    assert api.get("/notes").json()["complete"] is True
    assert api.get("/notes/entry").status_code == 200
    assert "entry" in tools([])["list_notes"].invoke({})


def interrupt(directory, monkeypatch, fault):
    publish = store._publish
    calls = []

    def fail(temp, target):
        calls.append(target)
        if fault == "after":
            publish(temp, target)
        raise OSError(5, "DO-NOT-SHOW", str(directory))

    if fault == "collision":
        def collide(*args):
            calls.append(True)
            raise FileExistsError("DO-NOT-SHOW")

        monkeypatch.setattr(store, "_publish", collide)
    elif fault in {"before", "after"}:
        monkeypatch.setattr(store, "_publish", fail)
    return calls


@pytest.mark.parametrize("fault", ["invalid", "before", "after", "collision", "ok"])
def test_post(api, directory, monkeypatch, fault):
    writes = interrupt(directory, monkeypatch, fault)
    payload = {"body": "" if fault == "invalid" else "正文", "title": "标题"}
    result = api.post("/notes", json=payload)
    data = result.json()
    assert "DO-NOT-SHOW" not in result.text
    assert str(directory) not in result.text
    assert len(writes) == {"before": 1, "after": 1, "collision": 8}.get(fault, 0)
    assert len(list(directory.glob("*.md"))) == int(fault in {"ok", "after"})
    if fault == "ok":
        assert data["ok"] is True
        assert api.get("/notes/" + data["note"]["id"]).json()["note"]["body"] == "正文"
    else:
        assert data["ok"] is False
        assert result.status_code == (400 if fault == "invalid" else 500)
        assert data["status"] == {"invalid": "invalid", "collision": "failed"}.get(fault, "unconfirmed")
        assert "note" not in data


@pytest.mark.parametrize("fault", ["before", "after", "collision", "ok", "read"])
def test_graph(directory, monkeypatch, fault):
    calls = interrupt(directory, monkeypatch, fault)
    action = "list_notes" if fault == "read" else "save_note"
    model = LocalModel(plan=[[action]])
    monkeypatch.setattr(tutor, "_llm", lambda: model)
    monkeypatch.setattr(tutor, "load_chunks", list)
    monkeypatch.setattr(tutor, "ensure_indexed", lambda _: None)
    monkeypatch.setattr(tutor, "ensure_bm25", lambda _: None)
    if fault == "read":
        def fail():
            raise PermissionError("DO-NOT-SHOW")

        monkeypatch.setattr(store, "notes_dir", fail)
    result, answer, outcomes = route(monkeypatch, "请保存笔记" if fault != "read" else "查看笔记")
    assert model.requests == [action]
    assert model.calls == (2 if fault == "ok" else 1)
    assert len(calls) == {"before": 1, "after": 1, "collision": 8}.get(fault, 0)
    assert len(list((directory / "reader-1").glob("*.md"))) == int(fault in {"ok", "after"})
    assert "DO-NOT-SHOW" not in answer[1] + result.text
    if fault == "ok":
        assert outcomes == ["ok"]
        assert result.text.count("event: notes\n") == 1
    else:
        assert outcomes == ["error"]
        assert "event: notes\n" not in result.text
        assert "已保存笔记" not in result.text
        expected = {"read": "读取失败", "collision": "保存失败"}.get(fault, "保存未确认")
        assert expected in result.text
        assert expected in answer[1]


def test_identity_and_source(api, directory):
    note = dict(body="正文", source="tutor", title="标题")
    assert TestClient(main.app).post("/notes", json=note).status_code == 401
    assert api.post("/notes", headers={"reader": "two"}, json=note).status_code == 409
    assert not list(directory.glob("*.md"))
    row = api.post("/notes", json=note).json()["note"]
    assert row["source"] == "tutor"
    other = {"reader": "two", "X-FinRAG-Account": "two"}
    assert api.get("/notes/" + row["id"]).json()["note"]["body"] == "正文"
    assert api.get("/notes/" + row["id"], headers=other).status_code == 404
    assert api.get("/notes", headers=other).json()["notes"] == []

@pytest.mark.parametrize("fault", ["invalid", "before", "after", "collision"])
def test_unacknowledged_tool(directory, monkeypatch, fault):
    writes = interrupt(directory, monkeypatch, fault)
    saved = []
    write = tools(saved)["save_note"]
    body = " " if fault == "invalid" else "完整"
    message = {"invalid": "不能为空", "collision": "保存失败"}.get(fault, "保存未确认")
    with pytest.raises((OSError, ValueError), match=message) as failure:
        write.invoke({"title": "备注", "body": body})
    assert not saved
    assert "DO-NOT-SHOW" not in str(failure.value)
    assert str(directory) not in str(failure.value)
    assert len(writes) == {"before": 1, "after": 1, "collision": 8}.get(fault, 0)
    paths = list(directory.glob("*.md"))
    assert len(paths) == int(fault == "after")
    if paths:
        assert store.get_note(paths[0].stem)["body"] == body


def test_existing_bound(api, directory, monkeypatch):
    order = ["bad-unreadable"] + [f"n{i}" for i in range(201)]
    damage(directory, monkeypatch, order)
    result = api.get("/notes?limit=300").json()
    assert len(result["notes"]) == 200
    assert result["notes"] == store.list_notes(limit=200)
    assert result["complete"] is False
    assert result["skipped"] == 1
