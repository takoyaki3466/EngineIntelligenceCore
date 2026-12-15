"""Choosing the engine at ``eic init`` (interactive prompt)."""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path

import pytest

from eic import cli


@pytest.fixture
def tty(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[str]]:
    answers: list[str] = []
    monkeypatch.setattr(cli.sys.stdin, "isatty", lambda: True, raising=False)
    monkeypatch.setattr("builtins.input", lambda prompt="": answers.pop(0))
    yield answers


def test_prompt_accepts_detected(unity_project: Path, tty: list[str]) -> None:
    tty.append("")
    assert cli.main(["init", str(unity_project)]) == 0
    cfg = json.loads((unity_project / ".eic" / "config.json").read_text(encoding="utf-8"))
    assert cfg["engine"] == "unity"


def test_prompt_retries_until_valid(unity_project: Path, tty: list[str]) -> None:
    tty += ["godot", "unity"]
    assert cli.main(["init", str(unity_project)]) == 0
    assert not tty


def test_prompt_choice_overrides_detection(unity_project: Path, tty: list[str]) -> None:
    tty.append("unreal")
    assert cli.main(["init", str(unity_project)]) == 0
    cfg = json.loads((unity_project / ".eic" / "config.json").read_text(encoding="utf-8"))
    assert cfg["engine"] == "unreal"
