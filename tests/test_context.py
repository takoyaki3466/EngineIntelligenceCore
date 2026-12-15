"""L0-L2 levels and the standard format of ``eic query``: no source lines below L3."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from eic.config import load_config
from eic.indexer import index_path, init_project
from eic.search.context import build_report
from eic.search.score import run_query
from eic.store.db import Store

QUERIES = ["ApplyDamage", "health bar value", "what is affected by HealthBar", "GameOverUI"]


def _source_lines(root: Path) -> list[str]:
    out: list[str] = []
    for p in (root / "Assets" / "Scripts").glob("*.cs"):
        for line in p.read_text(encoding="utf-8").splitlines():
            s = line.strip()
            if len(s) > 12 and s not in ("{", "}") and not s.startswith("public class"):
                out.append(s)
    return out


@pytest.fixture
def store(unity_project: Path) -> Store:
    init_project(unity_project, "unity")
    return Store(index_path(unity_project))


@pytest.mark.parametrize("level", ["L0", "L1", "L2"])
def test_levels_have_no_source_lines(store: Store, unity_project: Path, level: str) -> None:
    # L2 may show declared signatures (requirements 6.1); every other line must stay out
    sigs = {
        str(r[0])
        for r in store.conn.execute(
            "SELECT json_extract(attrs_json, '$.signature') FROM nodes "
            "WHERE json_extract(attrs_json, '$.signature') IS NOT NULL"
        )
    }
    lines = [s for s in _source_lines(unity_project) if s not in sigs]
    assert "health -= amount;" in lines
    cfg = load_config(unity_project)
    try:
        for text in QUERIES:
            res = run_query(store.conn, unity_project, cfg, text)
            rep, _ = build_report(store.conn, res, level, 20, "unity", "2022.3")
            out = rep.to_text() + rep.render(True)
            for s in lines:
                assert s not in out, (level, text, s)
    finally:
        store.close()


def test_level_contents(store: Store, unity_project: Path) -> None:
    cfg = load_config(unity_project)
    try:
        res = run_query(store.conn, unity_project, cfg, "ApplyDamage")
        l0, _ = build_report(store.conn, res, "L0", 5, "unity", "2022.3")
        assert l0.summary[0] == "engine: unity 2022.3"
        assert any(s.startswith("scenes: Assets/Scenes/Main.unity") for s in l0.summary)
        assert all(not f.confidence and not f.source for f in l0.findings)
        l1, ids = build_report(store.conn, res, "L1", 5)
        top = l1.findings[0]
        assert top.name == "PlayerController.ApplyDamage" and top.confidence == "confirmed"
        assert top.source.endswith(":17-25") and "signature" not in top.extra
        assert len(ids) == len(l1.findings)
        l2, _ = build_report(store.conn, res, "L2", 5)
        assert l2.findings[0].extra["signature"] == "public void ApplyDamage(int amount)"
        assert any("eic read" in n for n in l1.next)
        data = json.loads(l1.render(True))
        assert set(data) == {"task", "route", "findings", "next", "index"}
    finally:
        store.close()


def test_scene_l2_has_overrides_and_wiring(store: Store, unity_project: Path) -> None:
    cfg = load_config(unity_project)
    try:
        res = run_query(
            store.conn,
            unity_project,
            cfg,
            "unity://scene/Assets/Scenes/Main.unity::Canvas/RetryButton",
        )
        rep, _ = build_report(store.conn, res, "L2", 5)
        f = rep.findings[0]
        assert f.confidence == "confirmed"
        assert "components" in f.extra
    finally:
        store.close()


def test_impact_intent_uses_reverse_graph(store: Store, unity_project: Path) -> None:
    cfg = load_config(unity_project)
    try:
        res = run_query(store.conn, unity_project, cfg, "HealthBar", intent="impact")
        assert res.route.intent == "impact" and "G" in res.used
        names = {
            store.conn.execute("SELECT uri FROM nodes WHERE id=?", (c.nid,)).fetchone()[0]
            for c in res.candidates[:15]
        }
        assert any("Main.unity" in u for u in names)
    finally:
        store.close()
