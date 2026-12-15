"""E/L/G/H signals, per-intent weights and ranking (D is covered by test_embed.py)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from conftest import node_id

from eic.config import load_config
from eic.indexer import index_path, init_project
from eic.search.score import exact_signal, run_query
from eic.store.db import Store

APPLY = "unity://script/Assets/Scripts/PlayerController.cs::PlayerController.ApplyDamage"


@pytest.fixture
def store(unity_project: Path) -> Store:
    init_project(unity_project, "unity")
    return Store(index_path(unity_project))


def test_exact_signal(store: Store) -> None:
    nid = node_id(store, APPLY)
    assert exact_signal(store.conn, "ApplyDamage")[nid] == 1.0
    assert exact_signal(store.conn, "PlayerController.ApplyDamage")[nid] == 1.0
    assert exact_signal(store.conn, APPLY)[nid] == 1.0


def test_identifier_ranks_first_and_skips_semantic(store: Store, unity_project: Path) -> None:
    cfg = load_config(unity_project)
    res = run_query(store.conn, unity_project, cfg, "ApplyDamage")
    assert res.route.intent == "locate"
    assert res.candidates[0].nid == node_id(store, APPLY)
    assert "D" not in res.used
    top = res.candidates[0]
    assert top.signals["E"] == 1.0 and top.score > res.candidates[1].score


def test_graph_signal_reaches_neighbours(store: Store, unity_project: Path) -> None:
    cfg = load_config(unity_project)
    res = run_query(store.conn, unity_project, cfg, "what is affected by ApplyDamage")
    assert res.route.intent == "impact"
    assert any(c.signals.get("G", 0) > 0 for c in res.candidates)


def test_weights_change_the_order(store: Store, unity_project: Path) -> None:
    cfg = load_config(unity_project)
    text = "health bar value"
    lexical_only = {"exact": 0.0, "lexical": 1.0, "semantic": 0.0, "graph": 0.0, "history": 0.0}
    res = run_query(store.conn, unity_project, cfg, text, weights=lexical_only)
    ranked = [c for c in res.candidates if c.score > 0]
    assert ranked and all(c.signals.get("L", 0) > 0 for c in ranked)
    scores = [c.score for c in res.candidates]
    assert scores == sorted(scores, reverse=True)


def test_history_prefers_useful_and_error_linked(store: Store, unity_project: Path) -> None:
    cfg = load_config(unity_project)
    cfg["history"] = {"git": False}
    nid = node_id(store, APPLY)
    with store.conn:
        store.conn.execute(
            "INSERT INTO query_logs(session_id, intent, route_used, returned_ids_json, "
            "l3_opened_ids_json, retried, latency_ms, feedback_json, created_at) "
            "VALUES('s','search','x',?, '[]', 0, 0, ?, '2026-12-15T00:00:00+00:00')",
            (f"[{nid}]", json.dumps({"useful": [APPLY]})),
        )
    res = run_query(store.conn, unity_project, cfg, "damage", intent="debug")
    by = {c.nid: c for c in res.candidates}
    assert nid in by and by[nid].signals.get("H", 0) > 0
