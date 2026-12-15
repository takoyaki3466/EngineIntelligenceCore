"""Feedback: explicit labels and the observed proxies (L3 promotion, retry, convergence)."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import pytest

from eic import cli
from eic.learn import feedback
from eic.store.db import now_iso

ERR = Path(__file__).parent / "fixtures" / "errors" / "unity_errors.jsonl"


@pytest.fixture
def root(unity_project: Path) -> Path:
    assert cli.main(["init", str(unity_project), "--engine", "unity"]) == 0
    return unity_project


def run(root: Path, *args: str) -> int:
    return cli.main([*args, "--root", str(root)])


def logs(root: Path) -> list[sqlite3.Row]:
    con = sqlite3.connect(root / ".eic" / "index.db")
    con.row_factory = sqlite3.Row
    rows = con.execute("SELECT * FROM query_logs ORDER BY id").fetchall()
    con.close()
    return rows


def test_promotion_and_retry(root: Path) -> None:
    assert run(root, "query", "health bar", "--session", "s1") == 0
    assert run(root, "query", "HealthBar.SetValue", "--session", "s1") == 0
    assert run(root, "read", "HealthBar.SetValue", "--session", "s1") == 0
    rows = logs(root)
    assert [r["retried"] for r in rows] == [0, 1, 0]
    assert json.loads(rows[1]["l3_opened_ids_json"])  # returned, then read
    assert "health bar" not in json.dumps([dict(r) for r in rows])  # no query text stored
    assert run(root, "query", "x y z", "--session", "other") == 0
    assert logs(root)[-1]["retried"] == 0


def test_explicit_feedback_and_summary(root: Path, capsys: pytest.CaptureFixture[str]) -> None:
    uri = "unity://script/Assets/Scripts/HealthBar.cs::HealthBar.SetValue"
    assert run(root, "feedback", "--useful", uri) == 2  # needs a session
    assert run(root, "feedback", "--session", "s1") == 2  # needs a label
    assert run(root, "feedback", "--session", "s1", "--useful", uri, "nope://x") == 0
    assert "not in the index" in capsys.readouterr().out
    assert run(root, "feedback", "--session", "s1", "--failed") == 0
    capsys.readouterr()
    assert run(root, "feedback", "--summary", "--json") == 0
    data = json.loads(capsys.readouterr().out)
    s = {line.split(": ")[0]: line.split(": ")[1] for line in data["summary"]}
    assert s["useful_labels"] == "2" and s["failed_labels"] == "1"


def test_error_convergence(root: Path, capsys: pytest.CaptureFixture[str]) -> None:
    errors = root / ".eic" / "errors.jsonl"
    errors.write_text(ERR.read_text(encoding="utf-8"), encoding="utf-8")
    assert run(root, "query", "NullReferenceException ApplyDamage", "--session", "d") == 0
    lines = [x for x in errors.read_text(encoding="utf-8").splitlines() if "Exception" not in x]
    errors.write_text("\n".join(lines) + "\n", encoding="utf-8")
    assert run(root, "errors", "--dedup", "--session", "d") == 0
    capsys.readouterr()
    con = sqlite3.connect(root / ".eic" / "index.db")
    stats = feedback.summary(con)
    con.close()
    assert stats["debug_sessions"] == 1 and stats["error_convergence"] == 1.0


def test_retry_window() -> None:
    con = sqlite3.connect(":memory:")
    con.execute(
        "CREATE TABLE query_logs(id INTEGER PRIMARY KEY, session_id TEXT, intent TEXT, "
        "created_at TEXT)"
    )
    con.execute(
        "INSERT INTO query_logs(session_id, intent, created_at) VALUES('s','search',?)",
        ("2026-01-01T00:00:00+00:00",),
    )
    assert feedback.is_retry(con, "s", "locate", "2026-01-01T00:00:59+00:00")
    assert not feedback.is_retry(con, "s", "locate", "2026-01-01T00:01:01+00:00")
    assert not feedback.is_retry(con, "", "locate", now_iso())
    assert not feedback.is_retry(con, "s", "read", "2026-01-01T00:00:10+00:00")
