"""Schema v2, unit texts and the incremental FTS refresh."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from conftest import node_id

from eic.adapters.unity.adapter import UnityAdapter
from eic.indexer import index_path, init_project, run_update
from eic.search import fts
from eic.store.db import Store

PC = "unity://script/Assets/Scripts/PlayerController.cs::PlayerController.ApplyDamage"


def test_units_and_fts_built(unity_store: Store) -> None:
    n_nodes = unity_store.conn.execute("SELECT COUNT(*) FROM nodes").fetchone()[0]
    n_units = unity_store.conn.execute("SELECT COUNT(*) FROM search_units").fetchone()[0]
    n_fts = unity_store.conn.execute("SELECT COUNT(*) FROM nodes_fts").fetchone()[0]
    assert n_nodes == n_units == n_fts
    text = unity_store.conn.execute(
        "SELECT unit_text FROM search_units WHERE node_id=?", (node_id(unity_store, PC),)
    ).fetchone()[0]
    assert "method PlayerController.ApplyDamage" in text
    assert "words: apply damage" in text
    assert "HealthBar.SetValue" in text  # calls are named
    scene = unity_store.conn.execute(
        "SELECT s.unit_text FROM search_units s JOIN nodes n ON n.id=s.node_id WHERE n.uri=?",
        ("unity://scene/Assets/Scenes/Main.unity::Canvas/HUD/HealthBar",),
    ).fetchone()[0]
    assert "scene object Canvas/HUD/HealthBar" in scene and "components:" in scene


def test_search_terms_and_short_words() -> None:
    assert fts.query_terms("プレイヤーが死んだ時の処理 ApplyDamage x") == [
        "プレイヤー",
        "死",
        "時",
        "処理",
        "ApplyDamage",
    ]


def test_search_scores(unity_store: Store) -> None:
    hits = fts.search(unity_store.conn, "SetValue health")
    assert hits
    assert max(hits.values()) <= 1.0
    top = max(hits, key=lambda k: hits[k])
    uri = unity_store.conn.execute("SELECT uri FROM nodes WHERE id=?", (top,)).fetchone()[0]
    assert "HealthBar" in uri
    # a two-character term goes through LIKE
    assert fts.search(unity_store.conn, "UI")


def test_incremental_refresh_only_touches_changed(unity_project: Path) -> None:
    init_project(unity_project)
    store = Store(index_path(unity_project))
    try:
        before = dict(store.conn.execute("SELECT node_id, unit_hash FROM search_units").fetchall())
        p = unity_project / "Assets/Scripts/GameOverUI.cs"
        p.write_text(
            p.read_text(encoding="utf-8").replace("Refresh();", "Refresh(); // retry screen"),
            encoding="utf-8",
        )
        res = run_update(store, UnityAdapter(unity_project))
        assert 0 < res.fts_rebuilt < len(before)
        rows = store.conn.execute(
            "SELECT unit_text FROM nodes_fts WHERE nodes_fts MATCH ?", ('"retry screen"',)
        ).fetchall()
        assert rows
        res2 = run_update(store, UnityAdapter(unity_project))
        assert res2.fts_rebuilt == 0
    finally:
        store.close()


def test_removed_file_drops_rows(unity_project: Path) -> None:
    init_project(unity_project)
    store = Store(index_path(unity_project))
    try:
        (unity_project / "Assets/Scripts/IRefreshable.cs").unlink()
        (unity_project / "Assets/Scripts/IRefreshable.cs.meta").unlink()
        run_update(store, UnityAdapter(unity_project))
        orphans = store.conn.execute(
            "SELECT COUNT(*) FROM search_units WHERE node_id NOT IN (SELECT id FROM nodes)"
        ).fetchone()[0]
        assert orphans == 0
        assert not fts.search(store.conn, "IRefreshable.Refresh") or all(
            store.conn.execute("SELECT 1 FROM nodes WHERE id=?", (n,)).fetchone()
            for n in fts.search(store.conn, "IRefreshable")
        )
    finally:
        store.close()


def test_old_schema_is_rebuilt(unity_project: Path) -> None:
    init_project(unity_project)
    db = index_path(unity_project)
    conn = sqlite3.connect(db)
    conn.execute("UPDATE meta SET value='1' WHERE key='schema_version'")
    conn.execute("DROP TABLE nodes_fts")
    conn.commit()
    conn.close()
    store = Store(db)
    try:
        assert store.rebuilt
        assert store.get_meta("schema_version") == "2"
        assert store.conn.execute("SELECT COUNT(*) FROM nodes").fetchone()[0] == 0
        assert store.get_meta("engine") == "unity"
        from eic.indexer import ensure_fresh

        ensure_fresh(store, UnityAdapter(unity_project), no_update=False)
        assert store.conn.execute("SELECT COUNT(*) FROM nodes_fts").fetchone()[0] > 0
    finally:
        store.close()
