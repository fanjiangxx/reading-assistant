"""Run the unit suite with model-only dependencies unavailable."""

import sys
from importlib.abc import MetaPathFinder

import pytest

BLOCKED = {"torch", "sentence_transformers", "transformers"}


class _Blocker(MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if fullname.partition(".")[0] in BLOCKED:
            raise ModuleNotFoundError(f"Model dependency is unavailable in unit tests: {fullname}")
        return None


if __name__ == "__main__":
    sys.meta_path.insert(0, _Blocker())
    raise SystemExit(pytest.main(["-ra", *(sys.argv[1:] or ["tests"])]))
