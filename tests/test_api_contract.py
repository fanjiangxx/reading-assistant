"""Public API shape and authentication requirements."""

import pytest
from fastapi.testclient import TestClient

import main
from routers import chat

PROTECTED = {
    "GET": (
        "/ask", "/tutor", "/sessions", "/sessions/messages", "/library", "/book",
        "/book/text", "/book/pages", "/book/page", "/book/structure", "/book/locate",
        "/book/toc", "/book/section", "/book/context", "/notebook", "/notes", "/notes/{note_id}",
        "/upload/status", "/stats", "/practice", "/practice/{pid}",
    ),
    "POST": (
        "/ask/evidence", "/session/clear", "/sessions/new", "/sessions/stop", "/sessions/rename",
        "/sessions/delete", "/library/delete", "/upload", "/notes", "/notes/{note_id}", "/stop",
        "/practice", "/practice/{pid}",
    ),
    "DELETE": ("/library",),
    "PUT": ("/auth/credentials",),
}
PUBLIC = {
    "GET": ("/", "/health", "/version", "/auth/me"),
    "POST": ("/auth/login", "/auth/logout"),
}
MODEL_SETTINGS = {
    "GET": ("/settings/model",),
    "PUT": ("/settings/model",),
    "POST": ("/settings/model/test",),
    "DELETE": ("/settings/model",),
}


@pytest.mark.parametrize(
    ("method", "path"),
    [(method, path) for method, paths in PROTECTED.items() for path in paths],
)
def test_protected_routes_require_login(monkeypatch, method, path):
    monkeypatch.setattr(main.auth, "user_from_request", lambda _: None)
    target = path.replace("{note_id}", "sample").replace("{pid}", "sample")
    response = TestClient(main.app).request(method, target)
    assert response.status_code == 401
    assert response.headers["www-authenticate"] == "Bearer"
    assert response.json() == {"ok": False, "error": "未登录，请先登录。"}


def test_route_methods_and_paths():
    expected = {
        (method.lower(), path)
        for routes in (PROTECTED, PUBLIC, MODEL_SETTINGS)
        for method, paths in routes.items()
        for path in paths
    }
    actual = {
        (method, path)
        for path, operations in main.app.openapi()["paths"].items()
        for method in operations
    }
    assert actual == expected


def test_public_version_and_health(monkeypatch):
    monkeypatch.setattr(main, "db_status", dict)
    monkeypatch.setattr(main.cache, "status", dict)
    monkeypatch.setattr(main.rate_limit, "status", dict)
    monkeypatch.setattr(main.auth, "user_from_request", lambda _: None)
    client = TestClient(main.app)
    version = client.get("/version")
    assert version.status_code == 200
    assert set(version.json()) == {
        "multi_turn", "has_session_tree", "langsmith_tracing", "db", "redis", "rate_limit", "auth",
    }
    assert set(version.json()["auth"]) == {"enabled", "token_minutes", "cookie_secure"}
    assert client.get("/health").json() == {"ok": True}


def test_home_and_static_cache_contract():
    client = TestClient(main.app)
    home = client.get("/")
    assert home.status_code == 200
    assert "no-store" in home.headers["cache-control"]
    for path in ("/static/css/sidebar.css", "/static/js/app.js", "/static/tokens.css"):
        asset = client.get(path)
        assert asset.status_code == 200
        assert asset.headers["cache-control"] == "no-cache"
        revalidated = client.get(path, headers={"If-None-Match": asset.headers["etag"]})
        assert revalidated.status_code == 304


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("/ask", ["sources", "phase", "phase", "token", "done"]),
        ("/tutor", ["phase", "step", "phase", "token", "notes", "done"]),
    ],
)
def test_stream_event_names_stay_compatible(monkeypatch, path, expected):
    monkeypatch.setattr(main.auth, "user_from_request", lambda _: {"id": 1})
    monkeypatch.setattr(main.rate_limit, "check", lambda _: (True, {}))
    monkeypatch.setattr(chat, "langsmith_tracing_on", lambda: False)
    monkeypatch.setattr(chat, "begin_ask", lambda *a, **kw: ([], iter([(True, "", "答案")]), {}))
    monkeypatch.setattr(chat, "stream_tutor", lambda *a, **kw: iter([
        {"type": "step", "name": "search_book"},
        {"type": "token", "text": "答案"},
        {"type": "end", "notes_saved": [{"id": "sample"}]},
    ]))
    response = TestClient(main.app).get(path, params={"problem": "问题"})
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    assert [line.removeprefix("event: ") for line in response.text.splitlines()
            if line.startswith("event: ")] == expected
    assert "data: 答案" in response.text
    assert "data: ok" in response.text
