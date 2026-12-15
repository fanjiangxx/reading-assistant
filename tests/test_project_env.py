"""Project configuration checks using in-memory text only."""

import ast
import builtins
import importlib
import io
import os
import runpy
import sys
from pathlib import Path
from secrets import token_hex
from types import SimpleNamespace

import dotenv
import pytest

ROOT = Path(__file__).resolve().parents[1]
KEY = "DEEPSEEK_API_KEY"
URL = "DEEPSEEK_BASE_URL"
MODEL = "FINRAG_MODEL"
LOADERS = (
    "main.py", "vector_store.py", "cli_demo.py", "mcp_server.py",
    "eval/demo_query_rewrite.py", "eval/run_tutor_eval.py", "eval/run_tutor_hard.py",
)
EVALUATIONS = (
    "eval/run_baseline.py", "eval/run_retrieval_ablation.py",
    "eval/run_chunk_ablation.py", "eval/run_prompt_injection.py",
)


@pytest.fixture
def source(monkeypatch):
    state = SimpleNamespace(text="", reads=0)
    env = {k: os.environ[k] for k in ("SYSTEMROOT", "HOME", "USERPROFILE") if k in os.environ}
    env.update(LANGSMITH_TRACING="false", HF_HUB_OFFLINE="1")
    monkeypatch.setattr(os, "environ", env)
    original_open = builtins.open
    original_is_file = os.path.isfile

    def open_source(path, *args, **kwargs):
        if isinstance(path, (str, Path)) and Path(path).name == ".env":
            assert Path(path).absolute() == ROOT / ".env"
            state.reads += 1
            if state.text is None:
                raise FileNotFoundError
            if isinstance(state.text, Exception):
                raise state.text
            return io.StringIO(state.text, newline=None)
        return original_open(path, *args, **kwargs)

    def is_file(path):
        if isinstance(path, (str, Path)) and Path(path).name == ".env":
            return state.text is not None
        return original_is_file(path)

    monkeypatch.setattr(os.path, "isfile", is_file)
    monkeypatch.setattr(builtins, "open", open_source)
    monkeypatch.setattr(io, "open", open_source)
    return state


def assert_private(captured, *values):
    assert all(value[i:i + 6] not in captured for value in values for i in range(len(value) - 5))


@pytest.mark.parametrize("entry", LOADERS)
def test_actual_import_blocks_before_environment_changes(source, entry, monkeypatch):
    if entry == "mcp_server.py":
        server = SimpleNamespace(tool=lambda: lambda fn: fn)
        module = SimpleNamespace(FastMCP=lambda *_a, **_kw: server)
        monkeypatch.setitem(sys.modules, "mcp.server.fastmcp", module)
    value = token_hex(24)
    source.text = f"BEFORE=1\n{KEY}={value}\n\n export {KEY}=\n"
    with pytest.raises(ValueError, match=KEY) as failure:
        runpy.run_path(str(ROOT / entry))
    assert "2、4" in str(failure.value)
    assert "只保留一条" in str(failure.value)
    assert "BEFORE" not in os.environ
    assert KEY not in os.environ
    assert_private(str(failure.value), value)


@pytest.mark.parametrize("entry", EVALUATIONS)
def test_evaluation_stops_before_dataset_or_requests(source, monkeypatch, entry):
    source.text = f"{URL}=\n{URL}=\n"
    monkeypatch.setattr(sys, "argv", ["evaluation"])
    monkeypatch.setattr(Path, "read_bytes", lambda *_: pytest.fail("dataset opened"))
    monkeypatch.setattr(Path, "read_text", lambda *_a, **_kw: pytest.fail("dataset opened"))
    with pytest.raises(ValueError, match=URL):
        runpy.run_path(str(ROOT / entry))["main"]()


def test_rewrite_does_not_reach_model(source, monkeypatch):
    import gateway

    calls = []
    monkeypatch.setattr(gateway, "chat_once", lambda *_a, **_kw: calls.append(1) or "result")
    source.text = f"{KEY}={token_hex(32)}\n{KEY}={token_hex(32)}\n"
    with pytest.raises(ValueError, match=KEY):
        runpy.run_path(str(ROOT / "eval/demo_query_rewrite.py"))["main"]()
    assert calls == []


@pytest.mark.parametrize("entry", ["eval.run_baseline", "eval.run_retrieval_ablation"])
def test_lazy_load_does_not_become_an_ordinary_backend_error(source, monkeypatch, entry):
    source.text = f"{KEY}=\n{KEY}=\n"

    def load_backend(*_args, **_kwargs):
        runpy.run_path(str(ROOT / "vector_store.py"))
        raise RuntimeError("unexpected retrieval")

    monkeypatch.setitem(sys.modules, "pipeline", SimpleNamespace(begin_ask=load_backend))
    monkeypatch.setitem(sys.modules, "retrieve", SimpleNamespace(retrieve=load_backend))
    runner = importlib.import_module(entry)
    case = {"question": "文本", "doc_id": "unit", "doc_ids": ["unit"], "input_reason": ""}
    if entry.endswith("baseline"):
        with pytest.raises(ValueError, match=KEY):
            runner._consume(case)
    else:
        monkeypatch.setattr(runner, "target_error", lambda _: None)
        with pytest.raises(ValueError, match=KEY):
            runner.ranked_result(case, "bm25", 1)


@pytest.mark.parametrize("field", [URL, KEY, MODEL])
@pytest.mark.parametrize("second", ["same", "different", "empty", "bare"])
@pytest.mark.parametrize("override", [True, False])
def test_duplicate_definitions_never_apply(source, field, second, override, caplog, capsys):
    from project_env import ProjectEnvError, load_project_env

    initial, first, other = (token_hex(24) for _ in range(3))
    os.environ[field] = initial
    assignment = {"same": "=" + first, "different": "=" + other, "empty": "= ", "bare": ""}[second]
    source.text = (
        f"\ufeff# {field}=ignored\r\n\r\n  export '{field}' = '{first}'\r\n"
        f'OTHER="text\r\n{field}=ignored\r\nmore"\r\n\r\n\t{field}{assignment}  # ignored\r\n'
    )
    with pytest.raises(ProjectEnvError) as failure:
        load_project_env(override=override)
    message = str(failure.value)
    assert field in message
    assert "3、8" in message
    assert "只保留一条" in message
    assert "OTHER" not in os.environ
    assert os.environ[field] == initial
    output = capsys.readouterr()
    assert_private(repr(failure.value) + caplog.text + output.out + output.err, initial, first, other)


def test_collect_all_fields_and_physical_lines(source):
    from project_env import ProjectEnvError, check_project_env

    source.text = (
        f"\ufeff{MODEL}=\r  {KEY}= \r\n{URL}=\n\n\n"
        f"export {MODEL} =\n{KEY}\n# ignored\n\n'{URL}'=\n{MODEL}=\n"
    )
    with pytest.raises(ProjectEnvError) as failure:
        check_project_env()
    message = str(failure.value)
    for field, lines in ((MODEL, "1、6、11"), (KEY, "2、7"), (URL, "3、10")):
        assert field in message
        assert lines in message


@pytest.mark.parametrize("override", [True, False])
def test_single_definition_matches_dotenv_priority_and_expansion(source, override):
    from project_env import load_project_env

    process, file_value = token_hex(24), token_hex(24)
    os.environ[KEY] = process
    source.text = (
        f"# {KEY}=ignored\nOTHER=one\nexport OTHER=two\n"
        f"'{KEY}' = '{file_value}' # comment\n"
        f'BLOCK="heading\n{KEY}=text\n{MODEL}=text\nend"\n'
        f'{URL}="https://example.invalid/#route"\n{MODEL}=\n'
        "COPY=$" + "{" + KEY + "}\n"
    )
    assert load_project_env(override=override)
    assert source.reads == 1
    expected = file_value if override else process
    assert os.environ[KEY] == expected
    assert os.environ["COPY"] == expected
    assert os.environ[MODEL] == ""
    assert os.environ[URL] == "https://example.invalid/#route"
    assert os.environ["OTHER"] == "two"
    assert "heading\n" in os.environ["BLOCK"]


@pytest.mark.parametrize("disabled", [True, False])
def test_process_only_and_no_default_key(source, disabled):
    from model_settings import default_connection
    from project_env import load_project_env

    if disabled:
        os.environ["PYTHON_DOTENV_DISABLED"] = "true"
        source.text = f"{KEY}=\n{KEY}="
    else:
        source.text = None
    os.environ[MODEL] = "process-model"
    assert not load_project_env(override=True)
    assert source.reads == (0 if disabled else 1)
    assert default_connection().model == "process-model"
    assert default_connection().public()["has_key"] is False


def test_host_preflight_is_read_only_and_reports_limited_scope(source, capsys):
    value = token_hex(24)
    source.text = f"{KEY}={value}\n{KEY}={value}\n"
    with pytest.raises(SystemExit) as result:
        runpy.run_path(str(ROOT / "project_env.py"), run_name="__main__")
    assert result.value.code != 0
    output = capsys.readouterr()
    assert KEY in output.err
    assert "1、2" in output.err
    assert_private(output.out + output.err, value)
    source.text = f"{KEY}={value}\n"
    with pytest.raises(SystemExit) as result:
        runpy.run_path(str(ROOT / "project_env.py"), run_name="__main__")
    assert result.value.code == 0
    assert KEY not in os.environ
    output = capsys.readouterr()
    assert "Compose" in output.out
    assert_private(output.out + output.err, value)


def test_unreadable_input_is_not_quoted(source):
    from project_env import ProjectEnvError, load_project_env

    value = token_hex(24)
    source.text = OSError(value)
    with pytest.raises(ProjectEnvError) as failure:
        load_project_env(override=True)
    assert_private(str(failure.value), value)


def test_project_entry_points_use_one_loader():
    offenders = []
    for directory in (ROOT, ROOT / "routers", ROOT / "eval"):
        for path in directory.glob("*.py"):
            if path.name == "project_env.py":
                continue
            tree = ast.parse(path.read_text(encoding="utf-8-sig"))
            for node in ast.walk(tree):
                if isinstance(node, ast.ImportFrom) and (node.module or "").split(".")[0] == "dotenv":
                    offenders.append(path.name)
                if isinstance(node, ast.Import) and any(n.name.split(".")[0] == "dotenv" for n in node.names):
                    offenders.append(path.name)
    assert not offenders


def test_dotenv_contract_tracks_bindings_before_interpolation_or_collapse():
    from project_env import _model_lines

    sample = (
        f"\ufeff\n\nexport '{MODEL}' = \"line\n{URL}=text\"\n"
        f"# {KEY}=ignored\n\n  {KEY}\n{KEY}=\n  {URL}=#literal\n"
    )
    raw = dotenv.dotenv_values(stream=io.StringIO(sample), interpolate=False)
    assert raw == {MODEL: f"line\n{URL}=text", KEY: "", URL: "#literal"}
    assert list(_model_lines(sample)) == [(MODEL, 3), (KEY, 7), (KEY, 8), (URL, 9)]


@pytest.mark.parametrize("flag", ["1", "YES", "true", "t", "y", "false", "0"])
def test_disabled_switch_agrees_with_native_loader(source, flag):
    from project_env import load_project_env

    os.environ["PYTHON_DOTENV_DISABLED"] = flag
    source.text = f"{MODEL}=demo"
    applied = dotenv.load_dotenv(stream=io.StringIO(source.text))
    os.environ.pop(MODEL, None)
    assert load_project_env(override=False) == applied
    assert source.reads == int(applied)


@pytest.mark.parametrize("text", [None, "", "# no default\n"])
def test_missing_defaults_still_allow_login_and_model_settings(source, monkeypatch, text):
    from fastapi.testclient import TestClient

    source.text = text
    app = runpy.run_path(str(ROOT / "main.py"))
    user = {"id": 31, "username": "reader"}
    os.environ["FINRAG_JWT_SECRET"] = token_hex(32)
    monkeypatch.setattr(app["auth"], "authenticate", lambda *_: dict(user))
    monkeypatch.setattr(app["auth"], "_fetch_user", lambda *_: dict(user))
    monkeypatch.setattr(app["rate_limit"], "check", lambda _: (True, {}))
    client = TestClient(app["app"])
    assert client.get("/settings/model").status_code == 401
    response = client.post("/auth/login", json={"username": user["username"], "password": token_hex(16)})
    assert response.status_code == 200
    assert client.get("/auth/me").json()["user"] == user
    status = client.get("/settings/model")
    assert status.status_code == 200
    assert status.json()["has_key"] is False
    assert status.json()["source"] == "default"
    client.close()


def test_web_launcher_preflights_before_foreground_start_and_propagates_both_codes():
    script = (ROOT / "start_web.ps1").read_text(encoding="utf-8-sig")
    forbidden = (
        "get-ciminstance get-wmiobject win32_process get-process stop-process "
        "taskkill tasklist start-sleep start-process invoke-expression"
    )
    for command in forbidden.split():
        assert command not in script.casefold()
    check = script.index("project_env.py")
    start = script.index("main.py")
    assert check < script.index("$LASTEXITCODE") < start < script.rindex("$LASTEXITCODE")


@pytest.mark.parametrize("from_file", [True, False])
def test_single_web_default_and_process_only_settings(source, monkeypatch, from_file):
    from fastapi.testclient import TestClient

    value = token_hex(24)
    os.environ.update({URL: "https://api.openai.com/v1", MODEL: "process-model", KEY: token_hex(24)})
    source.text = (
        f"{URL}=https://api.deepseek.com\n{MODEL}=file-model\n{KEY}={value}\n"
        if from_file else None
    )
    app = runpy.run_path(str(ROOT / "main.py"))
    monkeypatch.setattr(app["auth"], "user_from_request", lambda _: {"id": 32, "username": "reader"})
    monkeypatch.setattr(app["rate_limit"], "check", lambda _: (True, {}))
    client = TestClient(app["app"])
    response = client.get("/settings/model")
    assert response.status_code == 200
    assert response.json()["model"] == ("file-model" if from_file else "process-model")
    assert response.json()["base_url"] == ("https://api.deepseek.com" if from_file else "https://api.openai.com/v1")
    assert response.json()["has_key"] is True
    assert_private(response.text, os.environ[KEY], value)
    client.close()


@pytest.mark.parametrize("entry", ["eval/run_tutor_eval.py", "eval/run_tutor_hard.py"])
def test_tutor_runner_retains_process_precedence_at_its_load_site(source, monkeypatch, entry):
    monkeypatch.setitem(sys.modules, "tutor_agent", SimpleNamespace(run_tutor=None))
    os.environ[MODEL] = "process-model"
    source.text = f"{MODEL}=file-model\n{URL}=https://example.invalid\n"
    runpy.run_path(str(ROOT / entry))
    assert os.environ[MODEL] == "process-model"
    assert os.environ[URL] == "https://example.invalid"


def test_similarly_named_fields_do_not_count_as_model_definitions(source):
    from project_env import check_project_env

    source.text = f"{MODEL}=\n{MODEL}_OTHER=\nFINRAG_TUTOR_MODEL=\nFINRAG_TUTOR_MODEL=\n"
    assert check_project_env()
    assert MODEL not in os.environ


def test_config_error_during_lazy_stream_is_not_scored(source, monkeypatch):
    from eval import run_baseline
    from project_env import ProjectEnvError, load_project_env

    source.text = f"{KEY}=\n{KEY}=\n"

    def stream():
        load_project_env(override=True)
        yield True, "", "answer"

    backend = SimpleNamespace(begin_ask=lambda *_a, **_kw: ([], stream(), {}))
    monkeypatch.setitem(sys.modules, "pipeline", backend)
    case = {"question": "文本", "doc_id": "unit", "doc_ids": ["unit"], "input_reason": ""}
    with pytest.raises(ProjectEnvError, match=KEY):
        run_baseline._consume(case)
