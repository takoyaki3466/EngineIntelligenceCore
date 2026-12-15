"""init / update / freshness check: scan -> extract -> apply -> resolve."""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from eic.adapters import registry
from eic.adapters.base import ChangeSet, EngineAdapter, EngineInfo
from eic.config import eic_dir, write_default_files
from eic.graph.resolve import resolve_all
from eic.logs import get_logger
from eic.store.db import Store, now_iso


class EicError(Exception):
    """An error with a CLI exit code."""

    def __init__(self, code: int, message: str) -> None:
        super().__init__(message)
        self.code = code


EXIT_OK, EXIT_INTERNAL, EXIT_ARGS, EXIT_NO_INDEX, EXIT_NOT_FOUND, EXIT_NOT_IMPL = range(6)


@dataclass
class UpdateResult:
    """What one update did."""

    changed_units: list[str] = field(default_factory=list)
    removed_units: list[str] = field(default_factory=list)
    stats: dict[str, int] = field(default_factory=dict)
    seconds: float = 0.0


def index_path(root: Path) -> Path:
    """``<root>/.eic/index.db``."""
    return eic_dir(root) / "index.db"


def find_root(start: Path) -> Path | None:
    """Walk up from ``start`` to the first folder that has ``.eic/index.db``."""
    cur = start.resolve()
    for d in (cur, *cur.parents):
        if index_path(d).is_file():
            return d
    return None


def open_store(root: Path) -> Store:
    """Open an existing index or raise EicError(3)."""
    if not index_path(root).is_file():
        raise EicError(EXIT_NO_INDEX, f"no index under {root} (run `eic init` first)")
    return Store(index_path(root))


def make_adapter(store: Store, root: Path) -> EngineAdapter:
    """Instantiate the adapter recorded in the index."""
    engine = store.get_meta("engine") or ""
    cls = registry.adapter_for(engine)
    if cls is None:
        raise EicError(EXIT_INTERNAL, f"unknown engine in index: {engine!r}")
    return cls(root)


def init_project(root: Path) -> tuple[EngineInfo, UpdateResult]:
    """Detect the engine, create ``.eic/`` and build the first index."""
    root = root.resolve()
    if not root.is_dir():
        raise EicError(EXIT_NOT_FOUND, f"not a folder: {root}")
    found = registry.detect(root)
    if found is None:
        raise EicError(EXIT_NOT_FOUND, f"no supported engine project found at {root}")
    cls, info = found
    write_default_files(root)
    store = Store(index_path(root))
    try:
        with store.conn:
            store.set_meta("engine", info.engine)
            store.set_meta("engine_version", info.version)
            store.set_meta("created_at", now_iso())
        result = run_update(store, cls(root), full=True)
    finally:
        store.close()
    return info, result


def run_update(store: Store, adapter: EngineAdapter, full: bool = False) -> UpdateResult:
    """Scan, extract and apply the changes atomically, then re-resolve references."""
    t0 = time.perf_counter()
    log = get_logger()
    since = {} if full else store.file_states()
    cs = adapter.scan_changes(since, full=full)
    res = UpdateResult(changed_units=cs.changed, removed_units=list(cs.removed))
    if cs.is_empty() and not full:
        with store.conn:
            store.save_file_states(cs.state)
        res.seconds = time.perf_counter() - t0
        return res
    delta = adapter.extract(cs)
    with store.conn:
        if full:
            store.clear_graph()
        stats = store.apply_delta(delta, adapter.engine)
        resolve_all(store.conn, adapter.externals())
        store.save_file_states(cs.state)
        store.set_meta("last_update", now_iso())
    res.stats = stats.as_dict()
    res.seconds = time.perf_counter() - t0
    log.info(
        "update full=%s changed=%d removed=%d stats=%s %.2fs",
        full,
        len(cs.changed),
        len(cs.removed),
        res.stats,
        res.seconds,
    )
    return res


def check_fresh(store: Store, adapter: EngineAdapter) -> ChangeSet:
    """Stat-only scan: which units changed since the last update."""
    return adapter.scan_changes(store.file_states())


def ensure_fresh(store: Store, adapter: EngineAdapter, no_update: bool) -> dict[str, Any]:
    """Update before a query unless ``no_update``; return INDEX info."""
    cs = check_fresh(store, adapter)
    status = "fresh"
    if not cs.is_empty():
        if no_update:
            status = "stale"
        else:
            run_update(store, adapter)
    counts = store.counts()
    return {
        "status": status,
        "unresolved_refs": counts["unresolved_refs"],
        "unindexed_files": counts["unindexed_files"],
    }
