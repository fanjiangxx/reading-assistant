"""Counterfactual inputs to the actual build checks. No shell or installer is run."""

import runpy
from pathlib import Path
from unittest.mock import patch

import pytest

ROOT = Path(__file__).absolute().parents[1]
CI = ".github/workflows/tests.yml"
COMPOSE = "docker-compose.yml"
BUILD = "tests/test_build_contract.py"


def exercise(guard, name, value):
    source = ROOT / ("tests/test_doc_contract.py" if guard == "host_port_overridable" else BUILD)
    original = Path.read_text
    present = Path.is_file

    def read(path, *args, **kw):
        if path == ROOT / name:
            return value
        return original(path, *args, **kw)

    def exists(path):
        return path == ROOT / "routers/probe.py" or present(path)

    with patch.object(Path, "read_text", read), patch.object(Path, "is_file", exists):
        runpy.run_path(str(source))["test_" + guard]()


def reject(guard, name, before, after):
    raw = (ROOT / name).read_text("utf8")
    changed = raw.replace(before, after, 1)
    assert changed != raw
    with pytest.raises(AssertionError):
        exercise(guard, name, changed)


@pytest.mark.parametrize("key", ["ports", "environment", "api"])
def test_duplicate_keys(key):
    indent = "  " if key == "api" else "    "
    line = indent + key + ":\n"
    reject("host_port_overridable", COMPOSE, line, indent + key + ': ["8088:8001"]\n' + line)


def test_wrong_owner():
    raw = (ROOT / COMPOSE).read_text("utf8")
    changed = (
        raw.replace("api_models:", "placeholder:")
        .replace("worker_models:", "api_models:")
        .replace("placeholder:", "worker_models:")
    )
    assert changed != raw
    with pytest.raises(AssertionError):
        exercise("default_cache_is_portable", COMPOSE, changed)


@pytest.mark.parametrize(
    "resource",
    [
        "static/js/workbench.js",
        "routers/practice.py",
        "cache.py",
        "static/tokens.css",
        "main.py",
        "worker.py",
        "static/answer/NOTICES.txt",
    ],
)
def test_missing_input(resource):
    reject("context_is_explicit", ".dockerignore", "!" + resource + "\n", "")


def test_extra_route():
    reject("context_is_explicit", ".dockerignore", "**\n", "**\n!routers/probe.py\n")


@pytest.mark.parametrize(
    ("source", "before", "after"),
    [
        (CI, '-c "$RUNNER_TEMP/constraints.txt"', ""),
        (CI, '-r "$RUNNER_TEMP/minimum.txt"', "-r different.txt"),
        (CI, '-c "$RUNNER_TEMP/constraints.txt"', "-c different.txt"),
        (CI, "python -m pip install", "echo python -m pip install"),
        ("Dockerfile", "-c constraints.txt -r runtime.txt", "-r runtime.txt"),
        ("Dockerfile", "-c constraints.txt -r full.txt", "-r full.txt"),
        ("Dockerfile", "-r cpu.txt", "-r full.txt"),
        ("Dockerfile", "-r runtime.txt", "-r full.txt"),
        ("Dockerfile", "--no-deps", ""),
        ("Dockerfile", "-c constraints.txt", "-c other.txt"),
        ("Dockerfile", "-r full.txt", "-r full.txt other-package"),
        ("Dockerfile", "python -m pip check", "echo python -m pip check"),
    ],
)
def test_commands_must_consume_exports(source, before, after):
    reject("dependencies_come_from_one_source", source, before, after)


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ('name = "markdown-it-py"\nversion = "4.2.0"', 'name = "markdown-it-py"\nversion = "0.0.1"'),
        ('name = "httpcore"\nversion =', 'name = "renamed-httpcore"\nversion ='),
        ('{ name = "fastapi", extra = ["standard"] }', '{ name = "fastapi" }'),
    ],
)
def test_inconsistent_lock(old, new):
    reject("requirements_agree_with_lock", "uv.lock", old, new)


def test_order_and_output_paths_are_not_fixed():
    ci = (ROOT / CI).read_text("utf8")
    changed = ci.replace("constraints.txt", "folder A/group.txt").replace(
        "minimum.txt", "folder A/unit.txt"
    )
    assert changed != ci
    exercise("dependencies_come_from_one_source", CI, changed)
