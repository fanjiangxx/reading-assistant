"""Validate model settings before python-dotenv collapses repeated definitions."""

import os
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from io import StringIO
from pathlib import Path

from dotenv import load_dotenv
from dotenv.main import _load_dotenv_disabled
from dotenv.parser import parse_stream

_SOURCE = Path(__file__).resolve().with_name(".env")
_startup_owner = ContextVar[str | None]("startup_owner", default=None)
_MODEL_FIELDS = {"DEEPSEEK_API_KEY", "DEEPSEEK_BASE_URL", "FINRAG_MODEL"}


class ProjectEnvError(ValueError):
    """A configuration error safe to show at startup."""


def _model_lines(text: str) -> Iterator[tuple[str, int]]:
    for binding in parse_stream(StringIO(text, newline=None)):
        if binding.error or binding.key is None:
            continue
        key = binding.key.upper() if os.name == "nt" else binding.key
        if key in _MODEL_FIELDS:
            # python-dotenv includes leading blank lines in the original binding.
            raw = binding.original.string
            whitespace = raw[:len(raw) - len(raw.lstrip())]
            yield key, binding.original.line + whitespace.count("\n")


def _checked_text() -> str | None:
    if _load_dotenv_disabled():
        return None
    try:
        with open(_SOURCE, encoding="utf-8") as source:
            text = source.read()
    except FileNotFoundError:
        return None
    except (OSError, UnicodeError):
        raise ProjectEnvError("无法读取项目根目录的 .env，请检查文件权限和 UTF-8 编码。") from None

    locations: dict[str, list[int]] = {}
    for key, line in _model_lines(text):
        locations.setdefault(key, []).append(line)
    repeated = [
        f"{key}（第{'、'.join(map(str, lines))}行）"
        for key, lines in locations.items() if len(lines) > 1
    ]
    if repeated:
        fields = "，".join(repeated)
        raise ProjectEnvError(f"项目根目录 .env 中的 {fields} 重复定义。请每个字段只保留一条定义后重试。")
    return text


def check_project_env() -> bool:
    """Check the source without applying it, returning whether a file was checked."""
    return _checked_text() is not None


def load_project_env(*, override: bool) -> bool:
    text = _checked_text()
    if text is None:
        return False
    return load_dotenv(stream=StringIO(text), override=override)


@contextmanager
def config_errors(module: str) -> Iterator[None]:
    """Keep imports catchable and report only the safe diagnostic at a CLI boundary."""
    try:
        yield
    except ProjectEnvError as exc:
        if module != "__main__":
            raise
        print(exc, file=sys.stderr)
        raise SystemExit(1) from None


@contextmanager
def startup_environment(module: str, *, override: bool) -> Iterator[None]:
    """Apply dotenv once per startup and still validate every nested load."""
    with config_errors(module):
        if _startup_owner.get() is not None:
            check_project_env()
            yield
            return
        load_project_env(override=override)
        token = _startup_owner.set(module)
        try:
            yield
        finally:
            _startup_owner.reset(token)


def main() -> int:
    try:
        checked = check_project_env()
    except ProjectEnvError as exc:
        print(exc, file=sys.stderr)
        return 1
    if checked:
        print("项目根目录 .env 中的模型地址、模型名和密钥未发现重复定义。")
    else:
        print("未找到项目根目录的 .env 或已禁用文件加载，本次未检查源文件。")
    print("仅检查源文件，无法从 Compose 已合并的环境变量判断是否存在重复定义。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
