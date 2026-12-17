"""Launch disposable foreground probes only, never the application or a live process probe."""

import json
import os
import shutil
import subprocess
import venv
from pathlib import Path

import dotenv
import pytest
from test_project_env import ROOT
from test_project_env import (
    test_web_launcher_preflights_before_foreground_start_and_propagates_both_codes as check_script,
)

SHELLS = [path for name in ("powershell.exe", "pwsh") if (path := shutil.which(name))]
CALLER = r"""
$ErrorActionPreference = 'Stop'
$PSNativeCommandUseErrorActionPreference = $true
$original = (Get-Location).Path
$port = $env:FINRAG_PORT
$path = $env:PATH
$options = @{}
if ($env:PROBE_HAS_PYTHON) { $options.Python = [string]$env:PROBE_PYTHON }
& $env:PROBE_SCRIPT @options
$result = $LASTEXITCODE
if ((Get-Location).Path -ne $original -or $port -ne $env:FINRAG_PORT -or $path -ne $env:PATH) { exit 97 }
if (!$PSNativeCommandUseErrorActionPreference -or $env:PROBE_CHILD) { exit 98 }
Write-Output 'returned to caller'
exit $result
"""
LITERAL_CALLER = r"""
$ErrorActionPreference = 'Stop'
Push-Location -LiteralPath $env:PROBE_LOCATION
try {
    if ($PWD.ProviderPath -cne $env:PROBE_LOCATION) { exit 95 }
    $source = Get-Item -LiteralPath $env:PROBE_SCRIPT
    Push-Location -LiteralPath $source.DirectoryName
    try {
        $script = Get-Command -Name "./$($source.Name)" -CommandType ExternalScript
    } finally {
        Pop-Location
    }
    if ($script.Path -cne $source.FullName) { exit 96 }
    $options = @{}
    if ($env:PROBE_HAS_PYTHON) { $options.Python = [string]$env:PROBE_PYTHON }
    & $script @options
    $result = $LASTEXITCODE
    if ($PWD.ProviderPath -cne $env:PROBE_LOCATION) { exit 97 }
    exit $result
} finally {
    Pop-Location
}
"""
PROBE = r"""
import io, json, os, runpy, sys
from pathlib import Path
here = Path(__file__).resolve()
os.environ["PROBE_CHILD"] = "child"
with (here.parent / "calls.jsonl").open("a", encoding="utf-8") as log:
    print(json.dumps([sys.executable, sys.argv, str(Path.cwd()), os.environ["FINRAG_PORT"]]), file=log)
if here.name == "project_env.py":
    if os.environ.get("PROBE_DUPLICATE"):
        def synthetic(path, **kw):
            assert path == here.with_name(".env")
            return io.StringIO("FINRAG_MODEL=hidden-first\nFINRAG_MODEL=hidden-second\n")
        sys.path.insert(0, os.environ["PROBE_DEPS"])
        runpy.run_path(str(here.with_name("preflight.py")), init_globals={"open": synthetic}, run_name="__main__")
    sys.exit(int(os.environ["PROBE_CHECK"]))
if os.environ.get("PROBE_BUSY"):
    print("address already in use", file=sys.stderr)
sys.exit(int(os.environ["PROBE_START"]))
"""


def interpreter(path):
    venv.EnvBuilder(with_pip=False, symlinks=os.name != "nt").create(path)
    return path / ("Scripts/python.exe" if os.name == "nt" else "bin/python")


def project(root):
    check_script()  # Refuse to run an old launcher even in a disposable copy.
    root.mkdir()
    shutil.copyfile(ROOT / "start_web.ps1", root / "start_web.ps1")
    for name in ("main.py", "project_env.py"):
        (root / name).write_text(PROBE, encoding="utf-8")
    return root


def calls(root):
    trace = root / "calls.jsonl"
    if not trace.exists():
        return []
    return [json.loads(line) for line in trace.read_text(encoding="utf-8").splitlines()]


def expected(root, python, *names):
    return [[str(python), [str(root / name)], str(root), "42319"] for name in names]


@pytest.fixture(params=SHELLS or [None])
def shell(request):
    if not request.param:
        pytest.skip("PowerShell unavailable")
    return request.param


def invoke(
    shell,
    caller,
    root,
    python=None,
    *,
    check=0,
    start=0,
    busy=False,
    duplicate=False,
    direct=False,
    literal_from=None,
):
    env = {
        name: os.environ[name]
        for name in ("SystemRoot", "COMSPEC", "PATHEXT")
        if name in os.environ
    }
    env.update(
        dict.fromkeys(
            ("TEMP", "TMP", "HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA"),
            str(caller),
        )
    )
    env.update(
        PATH=str(Path(shell).parent),
        PYTHONNOUSERSITE="1",
        PYTHONDONTWRITEBYTECODE="1",
        PYTHONUTF8="1",
        POWERSHELL_TELEMETRY_OPTOUT="1",
        FINRAG_PORT="42319",
        PROBE_SCRIPT=str(root / "start_web.ps1"),
        PROBE_DEPS=str(Path(dotenv.__file__).parents[1]),
        PROBE_CHECK=str(check),
        PROBE_START=str(start),
    )
    if busy:
        env["PROBE_BUSY"] = "1"
    if duplicate:
        env["PROBE_DUPLICATE"] = "1"
    args = [shell, "-NoLogo", "-NonInteractive", "-NoProfile"]
    if direct:
        args.extend(["-File", env["PROBE_SCRIPT"]])
        if python is not None:
            args.extend(["-Python", str(python)])
    else:
        if python is not None:
            env["PROBE_HAS_PYTHON"] = "1"
            env["PROBE_PYTHON"] = str(python)
        if literal_from is not None:
            env["PROBE_LOCATION"] = str(literal_from)
        args.extend(["-Command", LITERAL_CALLER if literal_from else CALLER])
    return subprocess.run(
        args, cwd=caller, env=env, capture_output=True, timeout=30, check=False
    )


def test_two_copies_use_their_own_environment_and_restore_parent(shell, tmp_path):
    first = project(tmp_path / "甲 [本] & 研读")
    second = project(tmp_path / "甲 [本] & 研读-copy")
    one = interpreter(first / ".venv")
    two = interpreter(second / ".venv")
    result = invoke(shell, second, first)
    assert result.returncode == 0, result.stderr
    assert b"returned to caller" in result.stdout
    assert calls(first) == expected(first, one, "project_env.py", "main.py")
    assert not calls(second)
    result = invoke(shell, first, second, direct=True)
    assert result.returncode == 0, result.stderr
    assert calls(second) == expected(second, two, "project_env.py", "main.py")
    assert calls(first) == expected(first, one, "project_env.py", "main.py")


@pytest.mark.parametrize(
    ("check", "start", "busy"), [(23, 0, False), (0, 7, False), (0, 48, True)]
)
def test_explicit_python_and_exit_codes(shell, tmp_path, check, start, busy):
    root = project(tmp_path / "应用 副本")
    interpreter(root / ".venv")
    python = interpreter(tmp_path / "指定 [独立] & 环境")
    result = invoke(
        shell,
        tmp_path,
        root,
        python.relative_to(tmp_path),
        check=check,
        start=start,
        busy=busy,
    )
    assert result.returncode == (check or start), result.stderr
    assert b"returned to caller" in result.stdout
    assert (b"address already in use" in result.stderr) == busy
    names = ["project_env.py"] if check else ["project_env.py", "main.py"]
    assert calls(root) == expected(root, python, *names)


@pytest.mark.parametrize(("check", "start"), [(0, 0), (23, 0), (0, 48)])
def test_file_invocation_returns_native_status_without_a_project_environment(
    shell, tmp_path, check, start
):
    root = project(tmp_path / "无默认环境")
    python = interpreter(tmp_path / "独立 环境")
    result = invoke(
        shell, tmp_path, root, python, check=check, start=start, direct=True
    )
    assert result.returncode == (check or start), result.stderr
    names = ["project_env.py"] if check else ["project_env.py", "main.py"]
    assert calls(root) == expected(root, python, *names)


@pytest.mark.parametrize("bad", [None, "absent.exe", "folder", "python; exit 0"])
def test_missing_or_invalid_interpreter_never_runs_a_fallback(shell, tmp_path, bad):
    root = project(tmp_path / "应用")
    if bad:
        interpreter(root / ".venv")
    (tmp_path / "folder").mkdir()
    result = invoke(shell, tmp_path, root, bad, direct=True)
    assert result.returncode != 0
    assert result.stderr
    assert not calls(root)


def test_real_preflight_rejects_duplicate_before_main(shell, tmp_path):
    root = project(tmp_path / "中文 目录")
    shutil.copyfile(ROOT / "project_env.py", root / "preflight.py")
    python = interpreter(tmp_path / "指定 环境")
    result = invoke(shell, tmp_path, root, python, duplicate=True, direct=True)
    assert result.returncode == 1
    assert b"FINRAG_MODEL" in result.stderr
    assert b"hidden-" not in result.stdout + result.stderr
    assert calls(root) == expected(root, python, "project_env.py")


def neighbors(tmp_path):
    paths = []
    for name in ("研读[甲]", "研读甲"):
        home = project(tmp_path / name)
        paths.append((home, interpreter(home / ".venv")))
    return paths


@pytest.mark.parametrize("direct", [True, False])
def test_exact_executable_not_a_matching_sibling(shell, tmp_path, direct):
    (literal, python), (neighbor, _) = neighbors(tmp_path)
    root = project(tmp_path / "正文 ; & 空格")
    result = invoke(shell, tmp_path, root, python, direct=direct)
    assert result.returncode == 0, result.stderr
    assert calls(root) == expected(root, python, "project_env.py", "main.py")
    assert not calls(literal)
    assert not calls(neighbor)


@pytest.mark.parametrize("check", [0, 37])
def test_file_relative_to_os_caller_even_when_host_changes_location(
    shell, tmp_path, check
):
    (literal, python), (neighbor, _) = neighbors(tmp_path)
    caller = literal / "出发"
    caller.mkdir()
    (neighbor / caller.name).mkdir()
    app = project(tmp_path / "应用")
    arg = os.path.relpath(python, caller)
    result = invoke(shell, caller, app, arg, direct=True, check=check)
    assert result.returncode == check, result.stderr
    names = ["project_env.py"] if check else ["project_env.py", "main.py"]
    assert calls(app) == expected(app, python, *names)
    assert not calls(neighbor)


@pytest.mark.parametrize("prefix", ["", "." + os.sep])
@pytest.mark.parametrize("paired", [True, False])
def test_relative_to_literal_powershell_location(shell, tmp_path, prefix, paired):
    if paired:
        (location, python), (neighbor, _) = neighbors(tmp_path)
    else:
        location = project(tmp_path / "独立 [无邻]")
        python = interpreter(location / ".venv")
    app = project(tmp_path / "应用")
    arg = prefix + str(python.relative_to(location))
    result = invoke(shell, tmp_path, app, arg, literal_from=location)
    assert result.returncode == 0, result.stderr
    assert calls(app) == expected(app, python, "project_env.py", "main.py")
    if paired:
        assert not calls(neighbor)


@pytest.mark.parametrize("explicit", [False, True])
def test_literal_entry_and_interpreter_with_neighbor(shell, tmp_path, explicit):
    (literal, python), (neighbor, _) = neighbors(tmp_path)
    result = invoke(
        shell, tmp_path, literal, python if explicit else None, literal_from=tmp_path
    )
    assert result.returncode == 0, result.stderr
    assert calls(literal) == expected(literal, python, "project_env.py", "main.py")
    assert not calls(neighbor)


def test_file_entry_cannot_silently_start_neighbor(shell, tmp_path):
    (literal, python), (neighbor, _) = neighbors(tmp_path)
    result = invoke(shell, tmp_path, literal, direct=True)
    assert not calls(neighbor)
    if result.returncode:
        assert result.returncode == 1
        assert b"entry" in result.stderr
        assert not calls(literal)
    else:
        assert calls(literal) == expected(literal, python, "project_env.py", "main.py")


@pytest.mark.parametrize("entry", ["missing", "empty", "invalid"])
def test_unusable_target_does_not_start_default(shell, tmp_path, entry):
    app = project(tmp_path / "默认")
    interpreter(app / ".venv")
    python = tmp_path / "broken.exe"
    if entry == "missing":
        app = tmp_path / "无脚本"
        app.mkdir()
    else:
        python.write_bytes(b"" if entry == "empty" else b"invalid executable")
    result = invoke(shell, tmp_path, app, python, direct=True)
    assert result.returncode != 0
    assert result.stderr
    assert not calls(app)


@pytest.mark.parametrize("literal", [False, True])
@pytest.mark.parametrize(
    ("value", "check", "start", "code", "count"),
    [
        (None, 0, 0, 0, 2),
        ("", 0, 0, 1, 0),
        ("absent.exe", 0, 0, 1, 0),
        (None, 37, 0, 37, 1),
        (None, 0, 71, 71, 2),
    ],
)
def test_option_presence_and_status(
    shell, tmp_path, literal, value, check, start, code, count
):
    root = project(tmp_path / "应用")
    python = interpreter(root / ".venv")
    result = invoke(
        shell,
        tmp_path,
        root,
        value,
        check=check,
        start=start,
        literal_from=tmp_path if literal else None,
    )
    assert calls(root) == expected(root, python, *("project_env.py", "main.py")[:count])
    assert result.returncode == code, result.stderr
    if not count:
        assert result.stderr
