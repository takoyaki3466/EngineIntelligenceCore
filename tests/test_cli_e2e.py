"""End to end through ``python -m eic`` in a subprocess."""

from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

SRC = str(Path(__file__).resolve().parents[1] / "src")


def eic(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    env = dict(os.environ, PYTHONPATH=SRC, PYTHONIOENCODING="utf-8")
    return subprocess.run(
        [sys.executable, "-m", "eic", *args],
        cwd=cwd,
        env=env,
        capture_output=True,
        stdin=subprocess.DEVNULL,
        text=True,
        encoding="utf-8",
    )


@pytest.fixture
def indexed(unity_project: Path) -> Path:
    r = eic(unity_project, "init", ".")
    assert r.returncode == 0, r.stderr
    return unity_project


def test_no_index_exit_3(tmp_path: Path) -> None:
    assert eic(tmp_path, "status").returncode == 3


def test_init_creates_files(indexed: Path) -> None:
    d = indexed / ".eic"
    for name in ("index.db", "config.json", ".gitignore", "inbox", "logs"):
        assert (d / name).exists(), name
    assert (d / "logs" / "eic.log").is_file()


def test_status(indexed: Path) -> None:
    r = eic(indexed, "status", "--json")
    data = json.loads(r.stdout)
    assert data["index"] == {"status": "fresh", "unresolved_refs": 1, "unindexed_files": 0}


def test_scene_map_text_and_depth(indexed: Path) -> None:
    r = eic(indexed, "scene-map", "Main")
    assert r.returncode == 0
    assert "TASK: scene-map Main" in r.stdout and "INDEX:" in r.stdout
    assert "Canvas/HUD/HealthBar" in r.stdout
    assert "components: HealthBar (+1 folded)" in r.stdout
    assert "PlayerController.MoveSpeed=8.5" in r.stdout
    shallow = json.loads(eic(indexed, "scene-map", "Main", "--depth", "1", "--json").stdout)
    assert [f["name"] for f in shallow["findings"]] == [
        "Assets/Scenes/Main.unity::Canvas",
        "Assets/Scenes/Main.unity::Player",
    ]
    assert eic(indexed, "scene-map", "Nope").returncode == 4


def test_inspect(indexed: Path) -> None:
    uri = "unity://scene/Assets/Scenes/Main.unity::Canvas/HUD/HealthBar"
    data = json.loads(eic(indexed, "inspect", uri, "--json").stdout)
    names = [f["name"] for f in data["findings"]]
    assert names[:3] == ["HealthBar", "RectTransform", "HealthBar"]
    comp = data["findings"][2]
    assert comp["script"] == "unity://script/Assets/Scripts/HealthBar.cs::HealthBar"
    assert "maxValue=100" in comp["overrides"]
    assert any(f.get("confidence") == "unresolved" for f in data["findings"])


def test_wiring_both_directions(indexed: Path) -> None:
    data = json.loads(eic(indexed, "wiring", "GameOverUI", "--json").stdout)
    by_name = {(f["name"], f["uri"]): f for f in data["findings"]}
    ev = by_name[
        ("BINDS_EVENT <-", "unity://scene/Assets/Scenes/Main.unity::Canvas/RetryButton#Button")
    ]
    assert ev["confidence"] == "confirmed"
    used = by_name[
        ("REFS_ASSET <-", "unity://scene/Assets/Scenes/Main.unity::Canvas/GameOverPanel#GameOverUI")
    ]
    assert used["confidence"] == "confirmed"
    confs = {f["confidence"] for f in data["findings"]}
    assert {"confirmed", "likely", "guess"} <= confs
    dyn = json.loads(eic(indexed, "wiring", "PlayerController.OnDeath", "--json").stdout)
    assert any(f["confidence"] == "dynamic_suspect" for f in dyn["findings"])


def test_impact(indexed: Path) -> None:
    data = json.loads(eic(indexed, "impact", "Assets/Scripts/HealthBar.cs", "--json").stdout)
    files = {f["name"]: f for f in data["findings"]}
    assert files["Assets/Scenes/Main.unity"]["confidence"] == "confirmed"
    assert files["Assets/Scripts/PlayerController.cs"]["confidence"] == "likely"
    assert eic(indexed, "impact").returncode == 2
    assert eic(indexed, "impact", "NoSuchThing").returncode == 4


def test_impact_git(indexed: Path) -> None:
    def git(*a: str) -> None:
        subprocess.run(["git", *a], cwd=indexed, check=True, capture_output=True)

    git("init", "-q")
    git("-c", "user.email=t@example.com", "-c", "user.name=t", "add", "-A")
    git("-c", "user.email=t@example.com", "-c", "user.name=t", "commit", "-qm", "init")
    jp = indexed / "Assets/日本 語"
    jp.mkdir()
    (jp / "Jp.cs").write_text("public class Jp { }\n", encoding="utf-8")
    git("-c", "user.email=t@example.com", "-c", "user.name=t", "add", "-A")
    git("-c", "user.email=t@example.com", "-c", "user.name=t", "commit", "-qm", "jp")
    (jp / "Jp.cs").write_text("public class Jp { void A() { } }\n", encoding="utf-8")
    from eic.cli import _git_changed

    assert "Assets/日本 語/Jp.cs" in _git_changed(indexed)
    gp = indexed / "Assets/Scripts/GameOverUI.cs"
    gp.write_text(gp.read_text(encoding="utf-8") + "\n// changed\n", encoding="utf-8")
    data = json.loads(eic(indexed, "impact", "--git", "--json").stdout)
    assert "Assets/Scenes/Main.unity" in {f["name"] for f in data["findings"]}


def test_read(indexed: Path) -> None:
    r = eic(indexed, "read", "PlayerController.ApplyDamage")
    assert "SOURCE: Assets/Scripts/PlayerController.cs:17-25" in r.stdout
    assert "healthBar.SetValue(health);" in r.stdout
    r = eic(indexed, "read", "Assets/Scripts/HealthBar.cs", "--lines", "3:3", "--json")
    assert json.loads(r.stdout)["text"].startswith("public class HealthBar")
    assert eic(indexed, "read", "../outside.txt").returncode == 2
    assert eic(indexed, "read", "Assets/Scripts/HealthBar.cs", "--lines", "5:2").returncode == 2


def test_bad_config_exit_2(indexed: Path) -> None:
    (indexed / ".eic" / "config.json").write_text("{broken", encoding="utf-8")
    assert eic(indexed, "status").returncode == 2
    (indexed / ".eic" / "config.json").write_text('{"limit": "x"}', encoding="utf-8")
    assert eic(indexed, "scene-map").returncode == 2


def test_query_logs_recorded(indexed: Path) -> None:
    eic(indexed, "wiring", "HealthBar", "--session", "s1")
    eic(indexed, "read", "HealthBar.SetValue", "--session", "s1")

    con = sqlite3.connect(indexed / ".eic" / "index.db")
    rows = con.execute(
        "SELECT intent, l3_opened_ids_json FROM query_logs WHERE session_id='s1' ORDER BY id"
    ).fetchall()
    con.close()
    assert [r[0] for r in rows] == ["wiring", "read"]
    assert json.loads(rows[1][1])


def test_stale_and_auto_update(indexed: Path) -> None:
    cs = indexed / "Assets/Scripts/HealthBar.cs"
    cs.write_text(cs.read_text(encoding="utf-8") + "\n", encoding="utf-8")
    r = json.loads(eic(indexed, "wiring", "HealthBar", "--no-update", "--json").stdout)
    assert r["index"]["status"] == "stale"
    r = json.loads(eic(indexed, "wiring", "HealthBar", "--json").stdout)
    assert r["index"]["status"] == "fresh"


def test_patch_dry_run_cli(indexed: Path) -> None:
    patch = indexed / "p.json"
    target = "unity://scene/Assets/Scenes/Main.unity::Canvas/HUD/HealthBar"
    op = {"op": "set_prop", "component": "HealthBar", "key": "maxValue", "value": 120}
    patch.write_text(json.dumps({"target_uri": target, "operations": [op]}), encoding="utf-8")
    r = eic(indexed, "patch", "p.json")
    assert (
        r.returncode == 0
        and "+  maxValue: 120" in r.stdout
        and "expected_hash: sha256:" in r.stdout
    )
    assert eic(indexed, "patch", "{not json").returncode == 2


def test_limit(indexed: Path) -> None:
    data = json.loads(eic(indexed, "scene-map", "--limit", "2", "--json").stdout)
    assert len(data["findings"]) == 2
    assert any("more not shown" in n for n in data["next"])


def test_query_semantic_off(indexed: Path) -> None:
    r = eic(indexed, "query", "ApplyDamage", "--session", "q1")
    assert r.returncode == 0, r.stderr
    assert "ROUTE: locate (single identifier)" in r.stdout
    assert "semantic:off" in r.stdout
    assert "PlayerController.ApplyDamage" in r.stdout
    data = json.loads(eic(indexed, "query", "health bar", "--json", "--no-embed").stdout)
    assert data["route"].endswith("semantic:off")
    assert data["findings"][0]["confidence"] in ("confirmed", "likely", "guess")
    assert eic(indexed, "query").returncode == 2
    assert eic(indexed, "query", "x", "--level", "L3").returncode == 2
    assert eic(indexed, "query", "x", "--intent", "nope").returncode == 2
    con = sqlite3.connect(indexed / ".eic" / "index.db")
    intent = con.execute("SELECT intent FROM query_logs WHERE session_id='q1'").fetchone()[0]
    con.close()
    assert intent == "locate"


def test_init_engine_choice(unity_project: Path) -> None:
    r = eic(unity_project, "init", ".", "--engine", "unity")
    assert r.returncode == 0, r.stderr
    cfg = json.loads((unity_project / ".eic" / "config.json").read_text(encoding="utf-8"))
    assert cfg["engine"] == "unity"
    assert eic(unity_project, "init", ".", "--engine", "godot").returncode == 2
    # an explicit choice wins over detection (with a warning)
    r = eic(unity_project, "init", ".", "--engine", "roblox")
    assert r.returncode == 0 and "using roblox as chosen" in r.stderr
    cfg["engine"] = "unreal"
    (unity_project / ".eic" / "config.json").write_text(json.dumps(cfg), encoding="utf-8")
    r = eic(unity_project, "status")
    assert r.returncode == 2 and "eic init --engine unreal" in r.stderr


def test_init_without_engine_needs_detection(tmp_path: Path) -> None:
    r = eic(tmp_path, "init", ".")
    assert r.returncode == 4 and "--engine" in r.stderr


def test_errors_dedup(indexed: Path) -> None:
    src = Path(__file__).parent / "fixtures" / "errors" / "unity_errors.jsonl"
    (indexed / ".eic" / "errors.jsonl").write_text(src.read_text(encoding="utf-8"), "utf-8")
    r = eic(indexed, "errors", "--dedup")
    assert r.returncode == 0, r.stderr
    assert "3 distinct errors, 5 occurrences" in r.stdout
    assert "count: 2" in r.stdout and "PlayerController.ApplyDamage" in r.stdout
    data = json.loads(eic(indexed, "errors", "--json").stdout)
    assert len(data["findings"]) == 5
    assert data["findings"][0]["name"].startswith("error: Missing sprite")
    compile_uri = next(f["uri"] for f in data["findings"] if f["name"].startswith("compile"))
    r = eic(indexed, "read", compile_uri)
    assert r.returncode == 0 and "SOURCE: Assets/Scripts/HealthBar.cs:7-17" in r.stdout
