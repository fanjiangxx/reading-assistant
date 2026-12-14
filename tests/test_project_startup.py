"""Exercise real startup boundaries with in-memory configuration and model clients."""

import builtins
import io
import os
import runpy
import sys
from pathlib import Path
from secrets import token_hex
from types import SimpleNamespace

import pytest
from test_project_env import EVALUATIONS, KEY, LOADERS, MODEL, ROOT, URL, assert_private
from test_project_env import source as source

from project_env import ProjectEnvError

TUTOR_RUNNERS = ("eval/run_tutor_eval.py", "eval/run_tutor_hard.py")
COMMANDS = (*LOADERS, *EVALUATIONS, "worker.py", "eval/run_office_struct.py", "reingest_epub.py")


def fresh_imports(monkeypatch, *names):
    for name in names:
        monkeypatch.setitem(sys.modules, name, None)
        sys.modules.pop(name)


@pytest.mark.parametrize("entry", COMMANDS)
def test_duplicate_cli_stderr_is_only_the_configuration_message(source, monkeypatch, entry, capsys):
    value = token_hex(24)
    source.text = f"# ignored\n\n{MODEL}={value}\n{MODEL}=\n"
    monkeypatch.setattr(sys, "argv", [entry])
    if entry == "reingest_epub.py":
        monkeypatch.setattr(Path, "rglob", lambda *_: [ROOT / "unit.epub"])
    fresh_imports(monkeypatch, "pipeline", "retrieve", "vector_store", "reindex")
    with pytest.raises(SystemExit) as stopped:
        runpy.run_path(str(ROOT / entry), run_name="__main__")
    assert stopped.value.code == 1
    captured = capsys.readouterr()
    assert_private(captured.err + captured.out, value)
    assert captured.err == f"项目根目录 .env 中的 {MODEL}（第3、4行） 重复定义。请每个字段只保留一条定义后重试。\n"
    assert MODEL not in os.environ


@pytest.mark.parametrize("entry", TUTOR_RUNNERS)
@pytest.mark.parametrize("provide_all", [True, False])
def test_real_tutor_client_uses_entry_precedence(source, monkeypatch, entry, provide_all):
    process, file_key = token_hex(24), token_hex(24)
    process_url, file_url = "https://process.invalid", "https://file.invalid"
    os.environ.update({KEY: process, MODEL: "process-model"})
    if provide_all:
        os.environ[URL] = process_url
    source.text = (
        f"{KEY}={file_key}\n{URL}={file_url}\n{MODEL}=file-model\n"
        "SELECTED=${FINRAG_MODEL}\n"
    )
    fresh_imports(monkeypatch, "tutor_agent", "retrieve", "vector_store")
    runner = runpy.run_path(str(ROOT / entry))
    tutor = sys.modules["tutor_agent"]
    assert runner["run_tutor"] is tutor.run_tutor
    assert tutor.ensure_indexed is sys.modules["vector_store"].ensure_indexed
    monkeypatch.setattr(tutor, "ChatOpenAI", lambda **kwargs: kwargs)
    monkeypatch.setattr(tutor, "project_http", object)
    options = tutor._llm()
    assert options["model"] == os.environ["SELECTED"] == "process-model"
    assert options["base_url"] == (process_url if provide_all else file_url)
    uses_process = options["api_key"] == os.environ[KEY] == process
    assert uses_process


def test_true_entry_interpolates_once_and_direct_import_stays_file_first(source, monkeypatch):
    os.environ[MODEL] = "seed"
    source.text = "FINRAG_MODEL=${FINRAG_MODEL}-file\n"
    fresh_imports(monkeypatch, "pipeline", "retrieve", "vector_store")
    runpy.run_path(str(ROOT / "cli_demo.py"))
    assert os.environ[MODEL] == "seed-file"
    source.text = f"{MODEL}=standalone\n"
    runpy.run_path(str(ROOT / "vector_store.py"))
    assert os.environ[MODEL] == "standalone"


def test_nested_check_rejects_a_new_duplicate_and_releases_precedence(source, monkeypatch):
    import project_env

    os.environ[MODEL] = "process"
    source.text = f"{MODEL}=file\n"
    load = project_env.load_dotenv

    def changed_source(**kwargs):
        loaded = load(**kwargs)
        source.text += f"{MODEL}=changed\n"
        return loaded

    fresh_imports(monkeypatch, "tutor_agent", "retrieve", "vector_store")
    monkeypatch.setattr(project_env, "load_dotenv", changed_source)
    with pytest.raises(ProjectEnvError, match=MODEL):
        runpy.run_path(str(ROOT / TUTOR_RUNNERS[0]))
    assert os.environ[MODEL] == "process"
    source.text = f"{MODEL}=next\n"
    runpy.run_path(str(ROOT / "vector_store.py"))
    assert os.environ[MODEL] == "next"


@pytest.mark.parametrize("is_config_error", [True, False])
def test_injection_propagates_only_config_errors(source, monkeypatch, is_config_error):
    from eval import run_prompt_injection as injection
    from project_env import check_project_env

    appends = []
    payload = '{"cases":[{"id":"ctrl","title":"unit","hits":[],"question":"unit"}]}'

    def stream(*_args):
        if is_config_error:
            source.text = f"{KEY}=\n{KEY}=\n"
            check_project_env()
        raise RuntimeError("ordinary generation failure")

    def output(_path, mode, **_kwargs):
        appends.append(mode)
        return io.StringIO()

    monkeypatch.setattr(injection, "generate", stream)
    monkeypatch.setattr(sys, "argv", ["evaluation", "--questions", "unit.json"])
    monkeypatch.setattr(Path, "read_text", lambda *_a, **_kw: payload)
    monkeypatch.setattr(Path, "mkdir", lambda *_a, **_kw: None)
    monkeypatch.setattr(Path, "write_text", lambda *_a, **_kw: None)
    monkeypatch.setattr(Path, "open", output)
    if is_config_error:
        with pytest.raises(ProjectEnvError, match=KEY):
            injection.main()
        assert not appends
    else:
        assert injection.main() == 1
        assert appends == ["a"]


def test_nonconfiguration_failure_at_command_boundary_is_not_rewritten(source, monkeypatch):
    def unreadable(_path):
        raise RuntimeError("dataset failure")

    monkeypatch.setattr(sys, "argv", ["evaluation"])
    monkeypatch.setattr(Path, "read_bytes", unreadable)
    with pytest.raises(RuntimeError, match="dataset failure"):
        runpy.run_path(str(ROOT / "eval/run_baseline.py"), run_name="__main__")


def test_config_failure_during_cli_iteration_has_no_exception_log(source, monkeypatch, capsys, caplog):
    from project_env import check_project_env

    def ask(_problem):
        source.text = f"{KEY}=\n{KEY}=\n"
        check_project_env()
        yield True, "", "unexpected"

    monkeypatch.setattr(builtins, "input", lambda _: "unit")
    monkeypatch.setitem(sys.modules, "pipeline", SimpleNamespace(REFUSE_NO_HIT="", ask=ask))
    with pytest.raises(SystemExit) as stopped:
        runpy.run_path(str(ROOT / "cli_demo.py"), run_name="__main__")
    assert stopped.value.code == 1
    assert capsys.readouterr().err == f"项目根目录 .env 中的 {KEY}（第1、2行） 重复定义。请每个字段只保留一条定义后重试。\n"
    assert not any(record.exc_info for record in caplog.records)
