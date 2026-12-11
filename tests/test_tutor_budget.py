"""Tutor 步数预算：默认值、覆盖规则、非法值兜底。

数字来自实测：20 题工具调用 p50=14 / p75=16 / max=36；跑飞的一次是 144 步。
"""

from __future__ import annotations

import pytest

import tutor_agent


def test_default_budget(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("FINRAG_TUTOR_MAX_ROUNDS", raising=False)
    assert tutor_agent._step_limits() == (12, 32)


def test_env_override(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FINRAG_TUTOR_MAX_ROUNDS", "20")
    assert tutor_agent._step_limits() == (20, 40)


def test_zero_falls_back_to_default(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FINRAG_TUTOR_MAX_ROUNDS", "0")
    assert tutor_agent._step_limits() == (12, 32)


def test_garbage_falls_back_to_default(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("FINRAG_TUTOR_MAX_ROUNDS", "abc")
    assert tutor_agent._step_limits() == (12, 32)