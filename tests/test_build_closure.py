"""Offline regressions for missing local imports and the actual CPU assertion."""

import runpy
from pathlib import Path
from unittest.mock import patch

import pytest

from tests.test_build_contract import selected_files
from tests.test_build_contract import test_context_is_explicit as check_context
from tests.test_build_mutations import reject

ROOT = Path(__file__).absolute().parents[1]
RULES = runpy.run_path(str(ROOT / "tests/build_rules.py"))


def test_missing_source_and_allowance():
    original = Path.read_text
    prior = set(RULES["modules"](ROOT))
    include = ROOT / "main.py"

    def added_import(path, *args, **kwargs):
        text = original(path, *args, **kwargs)
        return text + "\nimport absent_local_component\n" if path == include else text

    with patch.object(Path, "read_text", added_import):
        with pytest.raises(AssertionError, match="absent_local_component"):
            RULES["modules"](ROOT)
    assert prior <= selected_files()


def test_only_allowance_missing():
    files = RULES["modules"](ROOT)
    target = next(n for n in sorted(files) if n.startswith("routers/") and "__init__" not in n)
    reject("context_is_explicit", ".dockerignore", "!" + target, "")
    check_context()


def test_cpu_check_reversed():
    reject("dependencies_come_from_one_source", "Dockerfile", "cuda is None", "cuda is not None")


def test_external_dependencies_stay_external():
    original = Path.read_text

    def optional(path, *args, **kwargs):
        text = original(path, *args, **kwargs)
        if path == ROOT / "main.py":
            text += "\ntry:\n    import pytesseract\nexcept ImportError:\n    pass\n"
        return text

    prior = RULES["modules"](ROOT)
    with patch.object(Path, "read_text", optional):
        assert RULES["modules"](ROOT) == prior
    assert not any(n.startswith("tests/") for n in prior)


@pytest.mark.parametrize(("remove_import", "remove_file"), [(False, True), (True, True), (True, False)])
def test_stream_response_dependency_must_survive_packaging(remove_import, remove_file):
    target = ROOT / "sse_response.py"
    router = ROOT / "routers/chat.py"
    present, original = Path.is_file, Path.read_text

    def contents(path, *args, **kwargs):
        text = original(path, *args, **kwargs)
        if path == ROOT / ".dockerignore":
            assert "!" + target.name in text.splitlines()
            return "\n".join(line for line in text.splitlines() if line != "!" + target.name)
        if path == router and remove_import:
            lines = text.splitlines()
            kept = [line for line in lines if not line.startswith("from sse_response import ")]
            assert len(kept) + 1 == len(lines)
            return "\n".join(kept)
        return text

    def exists(path):
        return not (remove_file and path == target) and present(path)

    with patch.object(Path, "is_file", exists), patch.object(Path, "read_text", contents):
        reason = "unbound" if remove_import else "sse_response"
        with pytest.raises(AssertionError, match=reason):
            check_context()
