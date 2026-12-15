"""init / update / freshness check: scan -> extract -> apply -> resolve."""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from eic import errors as err
from eic import inbox
from eic.adapters import registry
from eic.adapters.base import ChangeSet, EngineAdapter, EngineInfo, GraphDelta
from eic.config import eic_dir, load_config, write_default_files
from eic.graph.resolve import resolve_all
from eic.logs import get_logger
from eic.search import embed, fts
from eic.store.db import ApplyStats, Store, now_iso


class EicError(Exception):
    """An error with a CLI exit code."""

    def __init__(self, code: int, message: str) -> None:
        super().__init__(message)
        self.code = code


DOWN_RETRY_S = 300
EXIT_OK, EXIT_INTERNAL, EXIT_ARGS, EXIT_NO_INDEX, EXIT_NOT_FOUND, EXIT_NOT_IMPL = range(6)
EXIT_REJECTED = 6  # patch refused / rolled back, or tuned weights failed the regression gate


@dataclass
class UpdateResult:
    """What one update did."""

    changed_units: list[str] = field(default_factory=list)
    removed_units: list[str] = field(default_factory=list)
    stats: dict[str, int] = field(default_factory=dict)
    seconds: float = 0.0
    fts_rebuilt: int = 0
    embedded: int = 0
    semantic: str = "off"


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
    """Instantiate the adapter chosen at ``init`` (``config.json`` ``engine``, else the index)."""
    engine = store.get_meta("engine") or ""
    chosen = str(load_config(root).get("engine") or engine)
    if chosen != engine:
        raise EicError(
            EXIT_ARGS,
            f"config.json engine is {chosen!r} but the index was built for {engine!r} "
            f"(run `eic init --engine {chosen}` to rebuild)",
        )
    cls = registry.adapter_for(engine)
    if cls is None:
        raise EicError(EXIT_INTERNAL, f"unknown engine in index: {engine!r}")
    return cls(root)


def choose_engine(root: Path, engine: str | None) -> tuple[type[EngineAdapter], EngineInfo]:
    """The adapter for ``engine`` (as chosen at init) or, when None, the detected one."""
    detected = registry.detect(root)
    if engine is None:
        if detected is None:
            raise EicError(
                EXIT_NOT_FOUND,
                f"no supported engine project found at {root} "
                f"(choose one with --engine {'|'.join(registry.ENGINES)})",
            )
        return detected
    if engine not in registry.ENGINES and registry.adapter_for(engine) is None:
        raise EicError(EXIT_ARGS, f"unknown engine {engine!r}")
    cls = registry.adapter_for(engine)
    if cls is None:
        raise EicError(EXIT_NOT_IMPL, f"engine {engine!r} is not supported yet (planned for P5)")
    info = cls.detect(root)
    if info is None:
        get_logger().warning("%s does not look like a %s project; indexing anyway", root, engine)
        info = EngineInfo(engine, "unknown", root)
    if detected is not None and detected[1].engine != engine:
        get_logger().warning("detected %s, using %s as chosen", detected[1].engine, engine)
    return cls, info


def init_project(root: Path, engine: str | None = None) -> tuple[EngineInfo, UpdateResult]:
    """Create ``.eic/`` for the chosen (or detected) engine and build the first index."""
    root = root.resolve()
    if not root.is_dir():
        raise EicError(EXIT_NOT_FOUND, f"not a folder: {root}")
    cls, info = choose_engine(root, engine)
    write_default_files(root, info.engine)
    db = index_path(root)
    if db.exists():  # re-init (possibly another engine): start from an empty index
        for suffix in ("", "-wal", "-shm"):
            Path(str(db) + suffix).unlink(missing_ok=True)
    store = Store(db)
    try:
        with store.conn:
            store.set_meta("engine", info.engine)
            store.set_meta("engine_version", info.version)
            store.set_meta("created_at", now_iso())
        result = run_update(store, cls(root), full=True)
    finally:
        store.close()
    return info, result


def run_update(
    store: Store, adapter: EngineAdapter, full: bool = False, no_embed: bool = False
) -> UpdateResult:
    """Scan, extract and apply the changes atomically, re-resolve references, then refresh
    the FTS rows of the touched units and (when enabled) their vectors."""
    t0 = time.perf_counter()
    log = get_logger()
    since = {} if full else store.file_states()
    cs = adapter.scan_changes(since, full=full)
    res = UpdateResult(changed_units=cs.changed, removed_units=list(cs.removed))
    pending = inbox.pending_files(adapter.root)
    if cs.is_empty() and not full and not pending and not errors_stale(store, adapter):
        with store.conn:
            store.save_file_states(cs.state)
        res.semantic = refresh_search(store, adapter.root, [], no_embed, res)
        res.seconds = time.perf_counter() - t0
        return res
    delta = adapter.extract(cs)
    units = None if full else sorted(set(cs.changed) | set(cs.removed))
    with store.conn:
        # neighbours of removed units name them in their texts: collect before they go
        before = [] if full else fts.affected_ids(store.conn, list(cs.removed))
        if full:
            store.clear_graph()
        stats = store.apply_delta(delta, adapter.engine)
        # plugin exports: after the files (files win), replayed whole after a rebuild
        ib = inbox.ingest(store, adapter.root, adapter.engine, replay=full or not since)
        e_stats = ingest_errors(store, adapter)
        resolve_all(store.conn, adapter.externals())
        if units is not None:
            touched = {inbox.unit_key(u) for u in ib.units} | set(ib.units)
            units = sorted(set(units) | touched | {err.ERRORS_UNIT})
        res.fts_rebuilt = fts.refresh(store.conn, adapter.root, units, before).rebuilt
        store.save_file_states(cs.state)
        store.set_meta("last_update", now_iso())
    inbox.finish(adapter.root, ib)
    res.stats = stats.as_dict()
    for extra in (e_stats, ib.stats):
        for key, value in extra.as_dict().items():
            if key != "units":
                res.stats[key] += value
    res.stats["inbox_units"] = len(ib.units)
    res.semantic = refresh_search(store, adapter.root, [], no_embed, res, after_update=True)
    res.seconds = time.perf_counter() - t0
    log.info(
        "update full=%s changed=%d removed=%d stats=%s fts=%d embedded=%d semantic=%s %.2fs",
        full,
        len(cs.changed),
        len(cs.removed),
        res.stats,
        res.fts_rebuilt,
        res.embedded,
        res.semantic,
        res.seconds,
    )
    return res


def refresh_search(
    store: Store,
    root: Path,
    units: list[str] | None,
    no_embed: bool,
    res: UpdateResult,
    after_update: bool = False,
) -> str:
    """FTS rows for ``units`` (all when None, or when rows are missing), then vectors for any
    unit lacking one. After a failed embedding call, query-time retries wait DOWN_RETRY_S."""
    n_nodes = store.conn.execute("SELECT COUNT(*) FROM nodes").fetchone()[0]
    n_units = store.conn.execute("SELECT COUNT(*) FROM search_units").fetchone()[0]
    if units == [] and n_nodes != n_units:
        units = None  # an interrupted refresh: repair everything
    if units is None or units:
        with store.conn:
            res.fts_rebuilt = fts.refresh(store.conn, root, units).rebuilt
    try:
        backend = embed.make_backend(load_config(root), no_embed)
    except embed.EmbedUnavailable as e:
        get_logger().warning("%s", e)
        return "unavailable"
    if backend is None:
        return "off"
    if embed.pending(store.conn, backend.model_id) == 0:
        return "on"
    down = store.get_meta("embed_down_at")
    if not after_update and down and time.time() - float(down) < DOWN_RETRY_S:
        return "unavailable"
    with store.conn:
        vr = embed.refresh_vectors(store.conn, backend)
        if vr.status == "unavailable":
            store.set_meta("embed_down_at", str(time.time()))
        else:
            store.conn.execute("DELETE FROM meta WHERE key='embed_down_at'")
    res.embedded = vr.embedded
    return vr.status


def errors_state(adapter: EngineAdapter) -> str:
    """Stat fingerprint of the adapter's error sources."""
    out: list[list[object]] = []
    for p in adapter.error_sources():
        if p.is_file():
            st = p.stat()
            out.append([p.as_posix(), st.st_mtime_ns, st.st_size])
    return json.dumps(sorted(out))


def errors_stale(store: Store, adapter: EngineAdapter) -> bool:
    """True when error sources changed since the last ingest."""
    return (store.get_meta("errors_state") or "[]") != errors_state(adapter)


def ingest_errors(store: Store, adapter: EngineAdapter) -> ApplyStats:
    """Replace the ``@errors`` unit with de-duplicated groups (inside the caller's
    transaction, after the code graph is applied). Returns the apply statistics."""
    state = errors_state(adapter)  # before reading: lines appended meanwhile stay "stale"
    try:
        occurrences = adapter.collect_errors()
    except OSError as e:
        get_logger().warning("cannot read errors: %s", e)
        occurrences = []
    groups = err.dedup(occurrences)
    ud = err.build_delta(store.conn, adapter.engine, groups)
    stats = store.apply_delta(GraphDelta(units={err.ERRORS_UNIT: ud}), adapter.engine)
    store.set_meta("errors_state", state)
    get_logger().info("errors: %d groups from %d occurrences", len(groups), len(occurrences))
    return stats


def check_fresh(store: Store, adapter: EngineAdapter) -> ChangeSet:
    """Stat-only scan: which units changed since the last update."""
    return adapter.scan_changes(store.file_states())


def ensure_fresh(
    store: Store, adapter: EngineAdapter, no_update: bool, no_embed: bool = False
) -> dict[str, Any]:
    """Update before a query unless ``no_update``; return INDEX info."""
    cs = check_fresh(store, adapter)
    status = "fresh"
    stale = not cs.is_empty() or bool(inbox.pending_files(adapter.root))
    if stale or store.rebuilt or errors_stale(store, adapter):
        if no_update:
            status = "stale"
        else:
            run_update(store, adapter, no_embed=no_embed)
            store.rebuilt = False
    if not no_update and status == "fresh":
        refresh_search(store, adapter.root, [], no_embed, UpdateResult())
    counts = store.counts()
    return {
        "status": status,
        "unresolved_refs": counts["unresolved_refs"],
        "unindexed_files": counts["unindexed_files"],
    }
