"""Embeddings: fake backend, vector cache, skip rules, unavailable backend, real Ollama."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from eic.adapters.unity.adapter import UnityAdapter
from eic.config import load_config
from eic.indexer import index_path, init_project, run_update
from eic.search import embed
from eic.search.score import run_query
from eic.store.db import Store


def _enable(root: Path, **extra: object) -> None:
    p = root / ".eic" / "config.json"
    cfg = json.loads(p.read_text(encoding="utf-8"))
    cfg["embedding"].update({"enabled": True, **extra})
    p.write_text(json.dumps(cfg), encoding="utf-8")


@pytest.fixture
def fake_store(unity_project: Path) -> Store:
    init_project(unity_project)
    _enable(unity_project, backend="fake")
    store = Store(index_path(unity_project))
    run_update(store, UnityAdapter(unity_project))
    return store


def test_vectors_built_and_reused(fake_store: Store, unity_project: Path) -> None:
    try:
        n = fake_store.conn.execute("SELECT COUNT(*) FROM chunks_vec").fetchone()[0]
        assert n == fake_store.conn.execute("SELECT COUNT(*) FROM search_units").fetchone()[0]
        backend = embed.FakeBackend()
        res = embed.refresh_vectors(fake_store.conn, backend)
        assert res.embedded == 0 and backend.calls == 0  # hashes unchanged
        # a full rebuild renumbers nodes but reuses vectors by content hash
        res_full = run_update(fake_store, UnityAdapter(unity_project), full=True)
        assert res_full.embedded == 0
    finally:
        fake_store.close()


def test_exact_query_never_embeds(fake_store: Store, unity_project: Path) -> None:
    try:
        backend = embed.FakeBackend()
        cfg = load_config(unity_project)
        res = run_query(fake_store.conn, unity_project, cfg, "ApplyDamage", None, backend)
        assert backend.calls == 0
        assert res.semantic == "skipped"
        res = run_query(
            fake_store.conn,
            unity_project,
            cfg,
            "unity://script/Assets/Scripts/HealthBar.cs::HealthBar",
            None,
            backend,
        )
        assert backend.calls == 0
        res = run_query(fake_store.conn, unity_project, cfg, "what updates the bar", None, backend)
        assert backend.calls == 1 and res.semantic == "on"
        assert "D" in res.used
        # the query vector comes from the cache the second time
        run_query(fake_store.conn, unity_project, cfg, "what updates the bar", None, backend)
        assert backend.calls == 1
        assert (unity_project / ".eic" / "cache" / "qvec.sqlite").is_file()
    finally:
        fake_store.close()


def test_semantic_off_and_unavailable(unity_project: Path) -> None:
    init_project(unity_project)
    store = Store(index_path(unity_project))
    try:
        cfg = load_config(unity_project)
        res = run_query(store.conn, unity_project, cfg, "health bar", None, None)
        assert res.semantic == "off" and res.candidates
        dead = embed.OllamaBackend("qwen3-embedding:0.6b", "http://127.0.0.1:9", timeout=1)
        res = run_query(store.conn, unity_project, cfg, "what updates the bar", None, dead)
        assert res.semantic == "unavailable"
        assert res.candidates  # lexical still answers
        assert "semantic:unavailable" in res.route_text()
    finally:
        store.close()


def test_update_survives_dead_backend(unity_project: Path) -> None:
    init_project(unity_project)
    _enable(unity_project, url="http://127.0.0.1:9", timeout=1)
    store = Store(index_path(unity_project))
    try:
        (unity_project / "Assets/Scripts/HealthBar.cs").write_text(
            "public class HealthBar { public void SetValue(float v) {} }", encoding="utf-8"
        )
        res = run_update(store, UnityAdapter(unity_project))
        assert res.semantic == "unavailable"
        assert res.fts_rebuilt > 0
    finally:
        store.close()


def test_pack_normalises() -> None:
    v = embed.unpack(embed.pack([3.0, 4.0]))
    assert abs(v[0] - 0.6) < 1e-6 and abs(v[1] - 0.8) < 1e-6


@pytest.mark.skipif(os.environ.get("EIC_OLLAMA_TEST") != "1", reason="set EIC_OLLAMA_TEST=1")
def test_ollama_qwen3_semantic(unity_project: Path) -> None:
    init_project(unity_project)
    _enable(unity_project)
    store = Store(index_path(unity_project))
    try:
        res_u = run_update(store, UnityAdapter(unity_project))
        assert res_u.semantic == "on"
        cfg = load_config(unity_project)
        backend = embed.make_backend(cfg)
        assert backend is not None
        res = run_query(
            store.conn,
            unity_project,
            cfg,
            "プレイヤーが死んだときにゲームオーバー画面を出す処理",
            None,
            backend,
        )
        assert res.semantic == "on"
        top = [
            store.conn.execute("SELECT name FROM nodes WHERE id=?", (c.nid,)).fetchone()[0]
            for c in res.candidates[:5]
        ]
        assert {"OnDeath", "ShowGameOver", "GameOverUI"} & set(top), top
    finally:
        store.close()
