"""Incremental update re-extracts only what changed."""

from __future__ import annotations

from pathlib import Path

from conftest import edges_from

from eic.adapters.unity.adapter import UnityAdapter
from eic.indexer import run_update
from eic.store.db import Store

HB = "unity://script/Assets/Scripts/HealthBar.cs::HealthBar"


def _ids(store: Store) -> dict[str, int]:
    return {r[0]: r[1] for r in store.conn.execute("SELECT uri, id FROM nodes")}


def test_cs_change(unity_project: Path, unity_store: Store) -> None:
    adapter = UnityAdapter(unity_project)
    assert run_update(unity_store, adapter).changed_units == []
    before = _ids(unity_store)

    cs = unity_project / "Assets/Scripts/HealthBar.cs"
    text = cs.read_text(encoding="utf-8")
    cs.write_text(
        text.replace(
            "    public void Refresh()\n    {\n    }",
            "    public void Refresh()\n    {\n        Flash();\n    }\n\n"
            "    public void Flash()\n    {\n    }",
        ),
        encoding="utf-8",
    )
    res = run_update(unity_store, adapter)
    assert res.changed_units == ["Assets/Scripts/HealthBar.cs"]
    assert res.stats["nodes_added"] == 1  # Flash
    assert res.stats["nodes_removed"] == 0
    after = _ids(unity_store)
    assert after[HB] == before[HB]  # identity kept
    assert (HB + ".Flash", "likely") in edges_from(unity_store, HB + ".Refresh", "CALLS")
    # scene wiring to the class still resolves after the update
    comp = "unity://scene/Assets/Scenes/Main.unity::Canvas/HUD/HealthBar#HealthBar"
    assert (HB, "confirmed") in edges_from(unity_store, comp, "REFS_ASSET")


def test_scene_change_and_removal(unity_project: Path, unity_store: Store) -> None:
    adapter = UnityAdapter(unity_project)
    scene = unity_project / "Assets/Scenes/Main.unity"
    scene.write_text(
        scene.read_text(encoding="utf-8").replace("      value: 8.5", "      value: 12"),
        encoding="utf-8",
    )
    res = run_update(unity_store, adapter)
    assert res.changed_units == ["Assets/Scenes/Main.unity"]
    assert res.stats["nodes_updated"] == 1  # only the Player instance
    val = unity_store.conn.execute(
        "SELECT value_text FROM props WHERE prop_key='PlayerController.MoveSpeed'"
    ).fetchone()[0]
    assert val == "12"

    (unity_project / "Assets/Scripts/GameOverUI.cs").unlink()
    (unity_project / "Assets/Scripts/GameOverUI.cs.meta").unlink()
    res = run_update(unity_store, adapter)
    assert res.removed_units == ["Assets/Scripts/GameOverUI.cs"]
    btn = "unity://scene/Assets/Scenes/Main.unity::Canvas/RetryButton#Button"
    assert edges_from(unity_store, btn, "BINDS_EVENT") == [(None, "unresolved")]
