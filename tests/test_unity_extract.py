"""Unity extraction: GUIDs, hierarchy, components, props, events, prefab overrides."""

from __future__ import annotations

from conftest import edges_from

from eic.store.db import Store

SCENE = "unity://scene/Assets/Scenes/Main.unity::"
SCRIPT = "unity://script/Assets/Scripts/"


def test_detect_version(unity_store: Store) -> None:
    assert unity_store.get_meta("engine") == "unity"
    assert unity_store.get_meta("engine_version") == "2022.3.20f1"


def test_assets_have_guids(unity_store: Store) -> None:
    rows = unity_store.conn.execute(
        "SELECT source_path, json_extract(attrs_json, '$.guid') FROM nodes WHERE kind='asset'"
    ).fetchall()
    guids = dict((r[0], r[1]) for r in rows)
    assert guids["Assets/Scripts/PlayerController.cs"] == "a1000000000000000000000000000001"
    assert guids["Assets/Prefabs/Player.prefab"] == "c1000000000000000000000000000001"
    assert len(guids) == 6


def test_hierarchy(unity_store: Store) -> None:
    assert edges_from(unity_store, SCENE + "Canvas", "CONTAINS") == [
        (SCENE + "Canvas/HUD", "confirmed"),
        (SCENE + "Canvas/GameOverPanel", "confirmed"),
        (SCENE + "Canvas/RetryButton", "confirmed"),
    ]
    assert (SCENE + "Canvas/HUD/HealthBar", "confirmed") in edges_from(
        unity_store, SCENE + "Canvas/HUD", "CONTAINS"
    )
    assert (SCENE + "Player", "confirmed") in edges_from(
        unity_store, "unity://asset/Assets/Scenes/Main.unity", "CONTAINS"
    )


def test_components_and_script_links(unity_store: Store) -> None:
    hb = SCENE + "Canvas/HUD/HealthBar"
    assert edges_from(unity_store, hb, "ATTACHES") == [
        (hb + "#RectTransform", "confirmed"),
        (hb + "#HealthBar", "confirmed"),
    ]
    refs = edges_from(unity_store, hb + "#HealthBar", "REFS_ASSET")
    assert (SCRIPT + "HealthBar.cs::HealthBar", "confirmed") in refs
    assert (None, "unresolved") in refs  # icon -> missing GUID


def test_props_skip_defaults(unity_store: Store) -> None:
    rows = unity_store.conn.execute(
        "SELECT n.uri, p.prop_key, p.value_text, p.is_override FROM props p "
        "JOIN nodes n ON n.id=p.node_id"
    ).fetchall()
    props = {(r[0], r[1]): (r[2], r[3]) for r in rows}
    comp = "unity://prefab/Assets/Prefabs/Player.prefab::Player#PlayerController"
    assert props[(comp, "MoveSpeed")] == ("5", 0)
    assert (comp, "healthBar") not in props  # empty reference skipped
    assert props[(SCENE + "Canvas/GameOverPanel", "m_IsActive")] == ("0", 0)
    assert all(not k.startswith("m_Script") for _, k in props)


def test_prefab_instance_overrides(unity_store: Store) -> None:
    player = SCENE + "Player"
    rows = unity_store.conn.execute(
        "SELECT p.prop_key, p.value_text, p.is_override, o.uri FROM props p "
        "JOIN nodes n ON n.id=p.node_id LEFT JOIN nodes o ON o.id=p.origin_node_id "
        "WHERE n.uri=?",
        (player,),
    ).fetchall()
    props = {r[0]: (r[1], r[2], r[3]) for r in rows}
    origin = "unity://prefab/Assets/Prefabs/Player.prefab::Player#PlayerController"
    assert props["PlayerController.MoveSpeed"] == ("8.5", 1, origin)
    refs = edges_from(unity_store, player, "REFS_ASSET")
    assert ("unity://asset/Assets/Prefabs/Player.prefab", "confirmed") in refs
    assert (SCENE + "Canvas/HUD/HealthBar#HealthBar", "confirmed") in refs


def test_unity_event(unity_store: Store) -> None:
    btn = SCENE + "Canvas/RetryButton#Button"
    assert edges_from(unity_store, btn, "BINDS_EVENT") == [
        (SCRIPT + "GameOverUI.cs::GameOverUI.ShowGameOver", "confirmed")
    ]
    ext = unity_store.conn.execute(
        "SELECT json_extract(e.attrs_json, '$.external_name') FROM edges e "
        "JOIN nodes s ON s.id=e.src_id WHERE s.uri=? AND e.rel='REFS_ASSET'",
        (btn,),
    ).fetchone()[0]
    assert ext == "UnityEngine.UI.Button"
