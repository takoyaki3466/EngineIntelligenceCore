"""P0: the dummy adapter through init/update."""

from __future__ import annotations

from pathlib import Path

from eic.adapters.dummy import DummyAdapter
from eic.indexer import index_path, init_project, run_update
from eic.store.db import Store


def _project(tmp_path: Path) -> Path:
    root = tmp_path / "dummy"
    root.mkdir()
    (root / ".eic_dummy").write_text("", encoding="utf-8")
    (root / "a.dummy").write_text(
        "node Main\nnode Helper\nedge Main CALLS Helper\nedge Main CALLS b.dummy::Util\n"
        "prop Main speed=5\n",
        encoding="utf-8",
    )
    (root / "b.dummy").write_text("node Util\n", encoding="utf-8")
    return root


def test_detect(tmp_path: Path) -> None:
    root = _project(tmp_path)
    info = DummyAdapter.detect(root)
    assert info is not None and info.engine == "dummy"
    assert DummyAdapter.detect(tmp_path) is None


def test_crud_and_incremental(tmp_path: Path) -> None:
    root = _project(tmp_path)
    info, res = init_project(root)
    assert info.engine == "dummy"
    assert res.stats["nodes_added"] == 3 and res.stats["edges_added"] == 2
    assert (root / ".eic" / "config.json").is_file()
    assert (root / ".eic" / ".gitignore").is_file()
    store = Store(index_path(root))
    adapter = DummyAdapter(root)
    try:
        conf = [r[0] for r in store.conn.execute("SELECT confidence FROM edges")]
        assert conf == ["confirmed", "confirmed"]

        assert run_update(store, adapter).changed_units == []  # nothing changed

        (root / "a.dummy").write_text(
            "node Main\nedge Main CALLS b.dummy::Util\nprop Main speed=9\n", encoding="utf-8"
        )
        res = run_update(store, adapter)
        assert res.changed_units == ["a.dummy"]
        assert res.stats["nodes_updated"] == 1 and res.stats["nodes_removed"] == 1
        assert (
            store.conn.execute("SELECT value_text FROM props WHERE prop_key='speed'").fetchone()[0]
            == "9"
        )

        (root / "b.dummy").unlink()
        res = run_update(store, adapter)
        assert res.removed_units == ["b.dummy"]
        assert store.counts()["unresolved_refs"] == 1  # Main -> Util is now dangling

        res = run_update(store, adapter, full=True)
        assert res.stats["nodes_added"] == 1
    finally:
        store.close()
