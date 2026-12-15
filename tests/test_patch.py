"""P6 structured patches: spec validation, lock, dry-run, apply, rollback, Unity and Roblox."""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

import pytest
from conftest import FIXTURES, edges_from

from eic import cli
from eic.indexer import index_path, init_project
from eic.patch import runner
from eic.patch.spec import PatchSpecError, parse
from eic.store.db import Store

SCENE = "Assets/Scenes/Main.unity"
HEALTH = f"unity://scene/{SCENE}::Canvas/HUD/HealthBar"
RETRY = f"unity://scene/{SCENE}::Canvas/RetryButton"
REFRESH = "unity://script/Assets/Scripts/GameOverUI.cs::GameOverUI.Refresh"
COMBAT = "roblox://place/game::ServerScriptService/Server/Combat"


def _patch(root: Path, obj: dict[str, Any], *flags: str) -> int:
    return cli.main(["patch", json.dumps(obj), "--root", str(root), "--json", *flags])


def _out(capsys: pytest.CaptureFixture[str]) -> dict[str, Any]:
    data: dict[str, Any] = json.loads(capsys.readouterr().out)
    return data


def _hash(root: Path, rel: str) -> str:
    return "sha256:" + runner.file_hash(root, rel)


def test_spec_validation() -> None:
    ok = parse(
        {"target_uri": "a://b/c", "operations": [{"op": "set_prop", "key": "k", "value": 1}]}
    )
    assert ok.operations[0].describe() == "set_prop k = 1"
    bads: list[Any] = [
        [],
        {"target_uri": "x", "operations": [{"op": "set_prop", "key": "k", "value": 1}]},
        {"target_uri": "a://b/c", "operations": []},
        {"target_uri": "a://b/c", "operations": [{"op": "drop_table"}]},
        {"target_uri": "a://b/c", "operations": [{"op": "set_prop", "key": "k"}]},
        {"target_uri": "a://b/c", "operations": [{"op": "set_prop", "key": "a: b", "value": 1}]},
        {"target_uri": "a://b/c", "operations": [{"op": "set_prop", "key": "k", "value": [[1]]}]},
        {"target_uri": "a://b/c", "expected_hash": "md5:1", "operations": [{"op": "x"}]},
    ]
    for bad in bads:
        with pytest.raises(PatchSpecError):
            parse(bad)


@pytest.fixture
def unity(unity_project: Path, capsys: pytest.CaptureFixture[str]) -> Path:
    assert cli.main(["init", str(unity_project), "--engine", "unity"]) == 0
    capsys.readouterr()
    return unity_project


def test_unity_set_prop_dry_run_then_apply(unity: Path, capsys: pytest.CaptureFixture[str]) -> None:
    op = {"op": "set_prop", "component": "HealthBar", "key": "maxValue", "value": 150}
    before = (unity / SCENE).read_text(encoding="utf-8")
    assert _patch(unity, {"target_uri": HEALTH, "operations": [op]}) == 0
    out = _out(capsys)
    assert "-  maxValue: 100" in out["diff"] and "+  maxValue: 150" in out["diff"]
    assert (unity / SCENE).read_text(encoding="utf-8") == before  # dry run writes nothing
    # --apply needs the lock; a wrong hash is refused with exit 6
    assert _patch(unity, {"target_uri": HEALTH, "operations": [op]}, "--apply") == 6
    wrong = {"target_uri": HEALTH, "expected_hash": "sha256:" + "0" * 64, "operations": [op]}
    assert _patch(unity, wrong, "--apply") == 6
    capsys.readouterr()
    good = {"target_uri": HEALTH, "expected_hash": _hash(unity, SCENE), "operations": [op]}
    assert _patch(unity, good, "--apply") == 0
    out = _out(capsys)
    assert out["applied"] is True
    text = (unity / SCENE).read_text(encoding="utf-8")
    assert "  maxValue: 150\n" in text and text.replace("maxValue: 150", "maxValue: 100") == before
    backups = list((unity / ".eic" / "backups").iterdir())
    assert (
        len(backups) == 1 and (backups[0] / "files" / SCENE).read_text(encoding="utf-8") == before
    )
    store = Store(index_path(unity))
    try:  # the index was updated, and the patch was logged as an L3 open
        row = store.conn.execute(
            "SELECT l3_opened_ids_json FROM query_logs WHERE intent='patch' ORDER BY id DESC"
        ).fetchone()
        assert json.loads(row[0])
    finally:
        store.close()


def test_unity_errors(unity: Path, capsys: pytest.CaptureFixture[str]) -> None:
    bad_key = {"op": "set_prop", "component": "HealthBar", "key": "nope", "value": 1}
    assert _patch(unity, {"target_uri": HEALTH, "operations": [bad_key]}) == 2
    no_comp = {"op": "set_prop", "component": "Rigidbody", "key": "m_Mass", "value": 1}
    assert _patch(unity, {"target_uri": HEALTH, "operations": [no_comp]}) == 2
    missing = {"target_uri": HEALTH + "X", "operations": [bad_key]}
    assert _patch(unity, missing) == 4
    attr = {"op": "set_attribute", "key": "k", "value": 1}
    assert _patch(unity, {"target_uri": HEALTH, "operations": [attr]}) == 5
    player = f"unity://scene/{SCENE}::Player"  # a prefab instance
    mv = {"op": "set_prop", "component": "PlayerController", "key": "MoveSpeed", "value": 9}
    assert _patch(unity, {"target_uri": player, "operations": [mv]}) == 5


def test_unity_bind_event(unity: Path, capsys: pytest.CaptureFixture[str]) -> None:
    op = {"op": "bind_event", "component": "Button", "source": "m_OnClick", "target_uri": REFRESH}
    patch = {"target_uri": RETRY, "expected_hash": _hash(unity, SCENE), "operations": [op]}
    assert _patch(unity, patch, "--apply") == 0, capsys.readouterr().err
    text = (unity / SCENE).read_text(encoding="utf-8")
    assert text.count("m_MethodName: Refresh") == 1
    store = Store(index_path(unity))
    try:
        edges = edges_from(store, RETRY + "#Button", "BINDS_EVENT")
        assert (REFRESH, "confirmed") in edges
    finally:
        store.close()
    capsys.readouterr()
    patch["expected_hash"] = _hash(unity, SCENE)
    assert _patch(unity, patch, "--apply") == 2  # already bound


def test_rollback_on_failed_verification(unity: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    before = (unity / SCENE).read_bytes()
    monkeypatch.setattr(runner, "_check_after", lambda *a: "forced failure")
    op = {"op": "set_prop", "component": "HealthBar", "key": "maxValue", "value": 7}
    patch = {"target_uri": HEALTH, "expected_hash": _hash(unity, SCENE), "operations": [op]}
    assert _patch(unity, patch, "--apply") == 6
    assert (unity / SCENE).read_bytes() == before
    store = Store(index_path(unity))
    try:
        hb = store.conn.execute(
            "SELECT p.value_text FROM props p JOIN nodes n ON n.id=p.node_id "
            "WHERE n.uri=? AND p.prop_key='maxValue'",
            (HEALTH + "#HealthBar",),
        ).fetchone()
        assert hb is None or hb[0] == "100"
    finally:
        store.close()


@pytest.fixture
def rbx(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> Path:
    dst = tmp_path / "roblox_min"
    shutil.copytree(FIXTURES / "roblox_min", dst)
    assert cli.main(["init", str(dst), "--engine", "roblox"]) == 0
    capsys.readouterr()
    return dst


def test_roblox_meta_model_and_project(rbx: Path, capsys: pytest.CaptureFixture[str]) -> None:
    meta = "src/server/Combat.meta.json"
    ops = [
        {"op": "set_attribute", "key": "BaseDamage", "value": 25},
        {"op": "set_prop", "key": "Disabled", "value": True},
    ]
    patch = {"target_uri": COMBAT, "expected_hash": _hash(rbx, meta), "operations": ops}
    assert _patch(rbx, patch, "--apply") == 0, capsys.readouterr().err
    data = json.loads((rbx / meta).read_text(encoding="utf-8"))
    assert data["attributes"]["BaseDamage"] == 25 and data["properties"]["Disabled"] is True
    # a script without a meta file gets one (locked on the script)
    util = "roblox://place/game::ReplicatedStorage/Shared/Util"
    op = {"op": "set_attribute", "key": "Version", "value": "2"}
    patch = {"target_uri": util, "expected_hash": _hash(rbx, "src/shared/Util.luau"),
             "operations": [op]}  # fmt: skip
    assert _patch(rbx, patch, "--apply") == 0
    assert json.loads((rbx / "src/shared/Util.meta.json").read_text(encoding="utf-8")) == {
        "attributes": {"Version": "2"}
    }
    # model.json child and project.json tree node
    diff = "roblox://place/game::ReplicatedStorage/Shared/Settings/Difficulty"
    model = "src/shared/Settings.model.json"
    patch = {"target_uri": diff, "expected_hash": _hash(rbx, model),
             "operations": [{"op": "set_prop", "key": "Value", "value": "Hard"}]}  # fmt: skip
    assert _patch(rbx, patch, "--apply") == 0
    assert "Hard" in (rbx / model).read_text(encoding="utf-8")
    ws = "roblox://place/game::Workspace"
    patch = {"target_uri": ws, "expected_hash": _hash(rbx, "default.project.json"),
             "operations": [{"op": "set_prop", "key": "Gravity", "value": 98.1}]}  # fmt: skip
    assert _patch(rbx, patch, "--apply") == 0
    tree = json.loads((rbx / "default.project.json").read_text(encoding="utf-8"))["tree"]
    assert tree["Workspace"]["$properties"]["Gravity"] == 98.1
    capsys.readouterr()
    store = Store(index_path(rbx))
    try:
        row = store.conn.execute(
            "SELECT p.value_text FROM props p JOIN nodes n ON n.id=p.node_id "
            "WHERE n.uri=? AND p.prop_key='attr:BaseDamage'",
            (COMBAT,),
        ).fetchone()
        assert row[0] == "25"
    finally:
        store.close()
    lobby = "roblox://place/places/Lobby.rbxlx::Workspace/SpawnPad"
    anchored: dict[str, Any] = {"op": "set_prop", "key": "Anchored", "value": True}
    assert _patch(rbx, {"target_uri": lobby, "operations": [anchored]}) == 5
    bind = {"op": "bind_event", "source": "x", "target_uri": "a://b/c"}
    assert _patch(rbx, {"target_uri": COMBAT, "operations": [bind]}) == 5


def test_unreal_is_unsupported(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    dst = tmp_path / "unreal_min"
    shutil.copytree(FIXTURES / "unreal_min", dst)
    init_project(dst, engine="unreal")
    uri = "unreal://code/Source/UnrealMin/Public/MyCharacter.h::AMyCharacter"
    op = {"op": "set_prop", "key": "Health", "value": 1}
    assert _patch(dst, {"target_uri": uri, "operations": [op]}) == 5


def test_yaml_values() -> None:
    from eic.adapters.unity.patch import yaml_value
    from eic.patch.plan import PatchInvalid

    assert yaml_value("Hello world") == "Hello world"
    assert yaml_value("true") == "'true'" and yaml_value("123") == "'123'"
    assert yaml_value("it's: x") == "'it''s: x'"
    assert yaml_value({"x": 1, "y": 2.5}) == "{x: 1, y: 2.5}"
    for bad in ("a\nb", "a\n", {"a}": 1}):
        with pytest.raises(PatchInvalid):
            yaml_value(bad)


def test_unity_guards(unity: Path, capsys: pytest.CaptureFixture[str]) -> None:
    # a non-event field must not borrow the next field's m_Calls
    op = {"op": "bind_event", "component": "Button", "source": "m_Interactable",
          "target_uri": REFRESH}  # fmt: skip
    assert _patch(unity, {"target_uri": RETRY, "operations": [op]}) == 2
    # a nested value is not overwritten by a scalar
    icon = {"op": "set_prop", "component": "Button", "key": "m_OnClick", "value": 1}
    assert _patch(unity, {"target_uri": RETRY, "operations": [icon]}) == 5


def test_roblox_unchanged_value_writes_nothing(
    rbx: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    meta = "src/server/Combat.meta.json"
    before = (rbx / meta).read_bytes()
    op = {"op": "set_attribute", "key": "BaseDamage", "value": 10}
    patch = {"target_uri": COMBAT, "expected_hash": _hash(rbx, meta), "operations": [op]}
    assert _patch(rbx, patch, "--apply") == 0
    assert (rbx / meta).read_bytes() == before
    assert not (rbx / ".eic" / "backups").exists()
