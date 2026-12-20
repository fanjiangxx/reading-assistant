"""Account continuity in a single-reader site. Use only synthetic accounts."""

import shutil
import subprocess
from contextlib import nullcontext
from pathlib import Path
from secrets import token_hex
from types import SimpleNamespace
from urllib.parse import quote

import pytest
from fastapi.testclient import TestClient

import auth
import db
import local_site
import main
import model_settings

UPDATE = "/auth/credentials"
ORIGIN = "http://testserver"
OWNER = "初始读者"


class Users:
    def __init__(self, password):
        self.users = {1: (OWNER, auth._password_hash.hash(password), 0), 2: ("访客", None, 0)}
        self.writes = 0
        self.conflict = False

    def execute(self, sql, params=()):
        if sql.startswith("UPDATE users"):
            name, encoded, uid, rev = params
            self.rowcount = 0
            if not self.conflict and self.users[uid][2] == rev:
                self.users[uid] = (name, encoded, rev + 1)
                self.rowcount = 1
                self.writes += 1
        elif sql.startswith("SELECT id, username"):
            self.result = next((
                (uid, *row) for uid, row in self.users.items()
                if (row[0] if "WHERE username" in sql else uid) == params[0]
            ), None)
        elif sql.startswith("SELECT id FROM users WHERE id=1"):
            self.result = (1,)
        elif sql.startswith("SELECT password_hash FROM users WHERE id=1"):
            self.result = (self.users[1][1],)
        else:
            raise AssertionError(sql)

    def fetchone(self):
        return self.result


@pytest.fixture
def desk(monkeypatch):
    monkeypatch.setenv("FINRAG_JWT_SECRET", token_hex(32))
    monkeypatch.setenv("FINRAG_PERSONAL_SITE", "1")
    password = token_hex(16)
    users = Users(password)
    monkeypatch.setattr(auth, "cursor", lambda: nullcontext(users))
    monkeypatch.setattr(db, "cursor", lambda: nullcontext(users))
    monkeypatch.setattr(db, "transaction", lambda: nullcontext(users))
    monkeypatch.setattr(main.rate_limit, "check", lambda _: (True, {}))
    client = TestClient(main.app)
    login = {"username": OWNER, "password": password}
    reply = client.post("/auth/login", json=login)
    assert reply.status_code == 200
    assert not reply.json()["user"]["personalized"]
    headers = {"origin": ORIGIN, auth.ACCOUNT_HEADER: quote(OWNER)}
    change = dict(username="读者_新", current_password=password, new_password=token_hex(20))
    yield SimpleNamespace(api=client, users=users, login=login, change=change, headers=headers)
    client.close()


@pytest.mark.parametrize("rename", [True, False])
def test_personalization_keeps_owner_and_revokes_old_logins(desk, monkeypatch, caplog, rename):
    if not rename:
        desk.change["username"] = OWNER
    events = []
    monkeypatch.setattr(model_settings.sessions, "reset", events.append)
    other = TestClient(main.app)
    assert other.post("/auth/login", json=desk.login).is_success
    result = desk.api.put(UPDATE, json=desk.change, headers=desk.headers)
    assert result.status_code == 204
    assert result.headers["cache-control"] == "no-store"
    assert events == [1]
    assert desk.api.get("/auth/me").status_code == 401
    assert other.get("/notes").status_code == 401
    assert other.get("/auth/me").status_code == 401
    assert desk.api.post("/auth/login", json=desk.login).status_code == 401
    auth.ensure_demo_user()
    fresh = dict(username=desk.change["username"], password=desk.change["new_password"])
    reply = desk.api.post("/auth/login", json=fresh)
    assert reply.json()["user"] == dict(id=1, username=fresh["username"], local_owner=True, personalized=True)
    assert local_site.eligible(1, "books")
    assert not local_site.eligible(2, "put")
    assert desk.users.writes == 1
    for value in [fresh["password"], desk.login["password"], desk.users.users[1][1]]:
        assert value not in reply.text + caplog.text


def test_update_requires_current_owner_and_valid_inputs(desk, monkeypatch):
    for key, value, status in [
        ("username", "非法/名字", 400), ("current_password", "wrong", 403),
        ("new_password", "short", 400), ("new_password", desk.login["password"], 400),
        ("new_password", " " * 20, 400), ("user_id", 2, 400),
    ]:
        result = desk.api.put(UPDATE, json={**desk.change, key: value}, headers=desk.headers)
        assert result.status_code == status
        assert desk.login["password"] not in result.text
    for headers in [{}, {"origin": ORIGIN}, {**desk.headers, "origin": "https://elsewhere.invalid"}]:
        assert desk.api.put(UPDATE, json=desk.change, headers=headers).status_code == 403
    desk.users.conflict = True
    assert desk.api.put(UPDATE, json=desk.change, headers=desk.headers).status_code == 409
    monkeypatch.setattr(main.rate_limit, "check", lambda _: (False, {}))
    assert desk.api.put(UPDATE, json=desk.change, headers=desk.headers).status_code == 429
    assert desk.users.writes == 0
    assert desk.api.get("/auth/me").is_success


def test_personal_site_never_shares_owner_library_with_other_database_users(desk):
    assert auth._fetch_user("username", "访客") is None
    assert not local_site.eligible(2, "books")
    visitor = TestClient(main.app)
    visitor.cookies.set(auth.COOKIE_NAME, auth.create_access_token(dict(id=2, username="访客", credential_version=0)))
    for url in ["/auth/me", "/library", "/notes", "/sessions", "/book/page", "/ask", "/tutor", "/settings/model"]:
        assert visitor.get(url).status_code == 401
    assert visitor.post("/notes", json={}).status_code == 401
    assert visitor.put(UPDATE, json=desk.change, headers=desk.headers).status_code == 401
    assert desk.users.writes == 0


def test_empty_library_does_not_install_a_public_password(desk, monkeypatch):
    desk.users.users[1] = ("demo", None, 0)
    monkeypatch.delenv("FINRAG_DEMO_PASSWORD", raising=False)
    auth.ensure_demo_user()
    assert desk.users.users[1][1] is None
    assert not auth.authenticate("demo", auth._demo_password())


def test_credentials_ui():
    subprocess.run(
        [shutil.which("node") or "node", "tests/test_credentials_ui.mjs"],
        cwd=Path(__file__).resolve().parents[1], check=True, timeout=20,
    )
