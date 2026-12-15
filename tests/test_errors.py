"""Error normalisation, de-duplication, graph links and ``eic errors``."""

from __future__ import annotations

import shutil
from pathlib import Path

from eic.adapters.base import NormalizedError
from eic.adapters.unity.adapter import UnityAdapter
from eic.errors import dedup, error_key, normalize_message, normalize_stack
from eic.indexer import ensure_fresh, index_path, init_project
from eic.store.db import Store

FIX = Path(__file__).parent / "fixtures" / "errors" / "unity_errors.jsonl"


def test_normalize() -> None:
    assert normalize_message("Missing sprite 0x7ffd1234 for slot 17\nmore") == (
        "Missing sprite <hex> for slot #"
    )
    st = normalize_stack("A.B () [0x00012] in <x>:0\n  C.D (at Assets/X.cs:45)\n")
    assert st == "A.B () in <x>:#\nC.D (at Assets/X.cs:#)"
    assert error_key("error", "x 1", "a:1") == error_key("error", "x 2", "a:9")
    assert error_key("error", "x 1", "") != error_key("warning", "x 1", "")


def test_dedup_counts_and_times() -> None:
    occ = [
        NormalizedError("Exception", "Boom 1", "A.B (at Assets/A.cs:3)", time="t2"),
        NormalizedError("exception", "Boom 2", "A.B (at Assets/A.cs:9)", time="t1"),
        NormalizedError("Error", "Other", time="t3"),
    ]
    groups = dedup(occ)
    assert [g.count for g in groups] == [1, 2]
    boom = groups[1]
    assert (boom.first, boom.last, boom.kind) == ("t1", "t2", "exception")
    assert (boom.file, boom.line) == ("Assets/A.cs", 3)
    assert boom.frames == ["A.B"]


def test_unity_errors_in_graph(unity_project: Path) -> None:
    init_project(unity_project, "unity")
    store = Store(index_path(unity_project))
    try:
        assert (
            store.conn.execute("SELECT COUNT(*) FROM nodes WHERE kind='error'").fetchone()[0] == 0
        )
        shutil.copy(FIX, unity_project / ".eic" / "errors.jsonl")
        info = ensure_fresh(store, UnityAdapter(unity_project), no_update=True)
        assert info["status"] == "stale"  # a new errors.jsonl makes the index stale
        ensure_fresh(store, UnityAdapter(unity_project), no_update=False)
        rows = store.conn.execute(
            "SELECT name, json_extract(attrs_json,'$.count') FROM nodes WHERE kind='error' "
            "ORDER BY name"
        ).fetchall()
        assert len(rows) == 3  # NRE x2, compile x1, sprite x2 ("Log" and bad line dropped)
        assert sorted(r[1] for r in rows) == [1, 2, 2]
        links = store.conn.execute(
            "SELECT d.uri, e.confidence FROM edges e JOIN nodes s ON s.id=e.src_id "
            "JOIN nodes d ON d.id=e.dst_id WHERE s.kind='error' ORDER BY d.uri"
        ).fetchall()
        uris = {u for u, _ in links}
        assert (
            "unity://script/Assets/Scripts/PlayerController.cs::PlayerController.ApplyDamage"
            in uris
        )
        assert "unity://script/Assets/Scripts/HealthBar.cs::HealthBar.SetValue" in uris
        assert {c for _, c in links} <= {"confirmed", "likely"}
        fts = store.conn.execute(
            "SELECT COUNT(*) FROM nodes_fts WHERE nodes_fts MATCH ?", ('"Clampp"',)
        ).fetchone()[0]
        assert fts == 1
        # errors survive a code change (re-ingested and re-linked)
        p = unity_project / "Assets/Scripts/GameOverUI.cs"
        p.write_text(p.read_text(encoding="utf-8") + "\n", encoding="utf-8")
        ensure_fresh(store, UnityAdapter(unity_project), no_update=False)
        n = store.conn.execute("SELECT COUNT(*) FROM nodes WHERE kind='error'").fetchone()[0]
        assert n == 3
    finally:
        store.close()
