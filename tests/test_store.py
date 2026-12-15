"""Store: schema, delta application and node identity."""

from __future__ import annotations

from pathlib import Path

from eic.adapters.base import EdgeSpec, GraphDelta, NodeSpec, PropSpec, UnitDelta
from eic.graph.resolve import resolve_all
from eic.store.db import Store
from eic.store.schema import TABLES


def _unit(hash_a: str = "h1", with_b: bool = True) -> UnitDelta:
    ud = UnitDelta()
    ud.nodes.append(NodeSpec("symbol", "t://x/f::A", "A", 1, 2, hash_a))
    if with_b:
        ud.nodes.append(NodeSpec("symbol", "t://x/f::B", "B", 3, 4, "hb"))
        ud.edges.append(EdgeSpec("t://x/f::A", "CALLS", {"uri": "t://x/f::B"}, "f:1"))
    ud.props.append(PropSpec("t://x/f::A", "speed", "5"))
    return ud


def test_all_tables_exist(tmp_path: Path) -> None:
    s = Store(tmp_path / "i.db")
    names = {r[0] for r in s.conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert set(TABLES) <= names
    assert s.get_meta("schema_version") == "2"
    s.close()


def test_apply_insert_update_delete(tmp_path: Path) -> None:
    s = Store(tmp_path / "i.db")
    with s.conn:
        st = s.apply_delta(GraphDelta(units={"f": _unit()}), "t")
        resolve_all(s.conn)
    assert (st.nodes_added, st.edges_added) == (2, 1)
    a_id = s.conn.execute("SELECT id FROM nodes WHERE uri='t://x/f::A'").fetchone()[0]
    row = s.conn.execute("SELECT dst_id, confidence FROM edges").fetchone()
    assert row["confidence"] == "confirmed" and row["dst_id"] is not None
    assert s.conn.execute("SELECT value_text FROM props").fetchone()[0] == "5"

    with s.conn:  # same content: nothing changes
        st = s.apply_delta(GraphDelta(units={"f": _unit()}), "t")
    assert (st.nodes_unchanged, st.nodes_updated, st.edges_added) == (2, 0, 0)

    with s.conn:  # A changes, B disappears
        st = s.apply_delta(GraphDelta(units={"f": _unit("h2", with_b=False)}), "t")
        resolve_all(s.conn)
    assert (st.nodes_updated, st.nodes_removed, st.edges_removed) == (1, 1, 1)
    assert s.conn.execute("SELECT id FROM nodes WHERE uri='t://x/f::A'").fetchone()[0] == a_id

    with s.conn:
        st = s.apply_delta(GraphDelta(removed=["f"]), "t")
    assert st.nodes_removed == 1
    assert s.conn.execute("SELECT COUNT(*) FROM nodes").fetchone()[0] == 0
    assert s.conn.execute("SELECT COUNT(*) FROM props").fetchone()[0] == 0
    s.close()


def test_unresolved_and_file_states(tmp_path: Path) -> None:
    s = Store(tmp_path / "i.db")
    ud = UnitDelta(
        nodes=[NodeSpec("symbol", "t://x/f::A", "A")],
        edges=[EdgeSpec("t://x/f::A", "CALLS", {"uri": "t://x/g::Missing"})],
    )
    with s.conn:
        s.apply_delta(GraphDelta(units={"f": ud}), "t")
        resolve_all(s.conn)
        s.save_file_states({"f": (1, 2, "abc")})
    assert s.counts()["unresolved_refs"] == 1
    assert s.file_states() == {"f": (1, 2, "abc")}
    s.close()
