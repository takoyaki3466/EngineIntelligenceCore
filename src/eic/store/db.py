"""Store access: meta, file states, and atomic GraphDelta application."""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from eic.adapters.base import FileState, GraphDelta, UnitDelta
from eic.store.schema import REBUILT, SCHEMA, SCHEMA_VERSION

FILE_PREFIX = "file:"


def now_iso() -> str:
    """Current UTC time in ISO 8601."""
    return datetime.now(UTC).isoformat(timespec="seconds")


@dataclass
class ApplyStats:
    """Counts from one ``apply_delta``."""

    units: int = 0
    nodes_added: int = 0
    nodes_updated: int = 0
    nodes_unchanged: int = 0
    nodes_removed: int = 0
    edges_added: int = 0
    edges_removed: int = 0

    def as_dict(self) -> dict[str, int]:
        return dict(self.__dict__)


class Store:
    """A connection to ``.eic/index.db``."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.conn = sqlite3.connect(str(path))
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.rebuilt = False
        has_meta = self.conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='meta'"
        ).fetchone()
        if has_meta:
            old = self.get_meta("schema_version")
            if old is not None and old != SCHEMA_VERSION:
                if old.isdigit() and int(old) > int(SCHEMA_VERSION):
                    self.conn.close()
                    raise RuntimeError(
                        f"{path} uses schema {old}, newer than this eic ({SCHEMA_VERSION}); "
                        "upgrade eic or delete the index"
                    )
                self._drop_for_rebuild()
        self.conn.executescript(SCHEMA)
        if self.get_meta("schema_version") != SCHEMA_VERSION:
            self.set_meta("schema_version", SCHEMA_VERSION)
            self.conn.commit()

    def _drop_for_rebuild(self) -> None:
        """Drop the graph and search tables and forget file states (next update rebuilds)."""
        with self.conn:
            for table in REBUILT:
                self.conn.execute(f"DROP TABLE IF EXISTS {table}")
            self.conn.execute("DELETE FROM meta WHERE key LIKE ?", (FILE_PREFIX + "%",))
        self.rebuilt = True

    def close(self) -> None:
        self.conn.close()

    # --- meta -------------------------------------------------------------
    def get_meta(self, key: str) -> str | None:
        row = self.conn.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        return None if row is None else str(row[0])

    def set_meta(self, key: str, value: str) -> None:
        self.conn.execute(
            "INSERT INTO meta(key, value) VALUES(?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, value),
        )

    def file_states(self) -> dict[str, FileState]:
        out: dict[str, FileState] = {}
        rows = self.conn.execute(
            "SELECT key, value FROM meta WHERE key LIKE ?", (FILE_PREFIX + "%",)
        )
        for row in rows:
            m, s, h = json.loads(row["value"])
            out[row["key"][len(FILE_PREFIX) :]] = (int(m), int(s), str(h))
        return out

    def save_file_states(self, state: dict[str, FileState]) -> None:
        self.conn.execute("DELETE FROM meta WHERE key LIKE ?", (FILE_PREFIX + "%",))
        self.conn.executemany(
            "INSERT INTO meta(key, value) VALUES(?, ?)",
            [(FILE_PREFIX + k, json.dumps(list(v))) for k, v in state.items()],
        )

    # --- delta ------------------------------------------------------------
    def clear_graph(self) -> None:
        # chunks_vec survives: vectors are reused by content hash after a full rebuild.
        for table in ("nodes", "edges", "props", "search_units", "nodes_fts"):
            self.conn.execute(f"DELETE FROM {table}")

    def apply_delta(self, delta: GraphDelta, engine: str) -> ApplyStats:
        """Apply ``delta`` inside the caller's transaction."""
        stats = ApplyStats(units=len(delta.units))
        for unit in delta.removed:
            ids = [
                r[0] for r in self.conn.execute("SELECT id FROM nodes WHERE source_path=?", (unit,))
            ]
            stats.nodes_removed += len(ids)
            stats.edges_removed += self._delete_nodes(ids)
        for unit, ud in delta.units.items():
            self._apply_unit(unit, ud, engine, stats)
        return stats

    def _delete_nodes(self, ids: list[int]) -> int:
        removed = 0
        for i in range(0, len(ids), 500):
            chunk = ids[i : i + 500]
            marks = ",".join("?" * len(chunk))
            cur = self.conn.execute(f"DELETE FROM edges WHERE src_id IN ({marks})", chunk)
            removed += cur.rowcount
            self.conn.execute(f"DELETE FROM props WHERE node_id IN ({marks})", chunk)
            self.conn.execute(f"DELETE FROM chunks_vec WHERE node_id IN ({marks})", chunk)
            self.conn.execute(f"DELETE FROM nodes WHERE id IN ({marks})", chunk)
        return removed

    def _apply_unit(self, unit: str, ud: UnitDelta, engine: str, stats: ApplyStats) -> None:
        c = self.conn
        ts = now_iso()
        old = {
            r["uri"]: r
            for r in c.execute(
                "SELECT id, uri, content_hash, name, line_start, line_end, attrs_json, kind "
                "FROM nodes WHERE source_path=?",
                (unit,),
            )
        }
        uri_to_id: dict[str, int] = {}
        seen: set[str] = set()
        for n in ud.nodes:
            if n.uri in seen:
                continue
            seen.add(n.uri)
            attrs = json.dumps(n.attrs, sort_keys=True, ensure_ascii=False)
            row = (
                old.get(n.uri)
                or c.execute(
                    "SELECT id, uri, content_hash, name, line_start, line_end, attrs_json, kind "
                    "FROM nodes WHERE uri=?",
                    (n.uri,),
                ).fetchone()
            )
            if row is None:
                cur = c.execute(
                    "INSERT INTO nodes(engine, kind, uri, name, source_path, line_start, "
                    "line_end, content_hash, attrs_json, updated_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
                    (
                        engine,
                        n.kind,
                        n.uri,
                        n.name,
                        unit,
                        n.line_start,
                        n.line_end,
                        n.content_hash,
                        attrs,
                        ts,
                    ),
                )
                uri_to_id[n.uri] = int(cur.lastrowid or 0)
                stats.nodes_added += 1
                continue
            uri_to_id[n.uri] = int(row["id"])
            same = (
                row["content_hash"] == n.content_hash
                and row["name"] == n.name
                and row["kind"] == n.kind
                and row["line_start"] == n.line_start
                and row["line_end"] == n.line_end
                and row["attrs_json"] == attrs
                and n.uri in old
            )
            if same:
                stats.nodes_unchanged += 1
                continue
            c.execute(
                "UPDATE nodes SET engine=?, kind=?, name=?, source_path=?, line_start=?, "
                "line_end=?, content_hash=?, attrs_json=?, updated_at=? WHERE id=?",
                (
                    engine,
                    n.kind,
                    n.name,
                    unit,
                    n.line_start,
                    n.line_end,
                    n.content_hash,
                    attrs,
                    ts,
                    row["id"],
                ),
            )
            stats.nodes_updated += 1
        gone = [int(r["id"]) for u, r in old.items() if u not in seen]
        stats.nodes_removed += len(gone)
        stats.edges_removed += self._delete_nodes(gone)

        # Edges: diff by key among the unit's own (non-derived) edges.
        ids = list(uri_to_id.values())
        old_edges: dict[str, int] = {}
        for i in range(0, len(ids), 500):
            chunk = ids[i : i + 500]
            marks = ",".join("?" * len(chunk))
            for r in c.execute(
                f"SELECT id, attrs_json FROM edges WHERE src_id IN ({marks})", chunk
            ):
                a = json.loads(r["attrs_json"])
                if a.get("derived"):
                    c.execute("DELETE FROM edges WHERE id=?", (r["id"],))
                    continue
                old_edges[str(a.get("key", ""))] = int(r["id"])
        new_keys: set[str] = set()
        for e in ud.edges:
            src = uri_to_id.get(e.src_uri)
            if src is None:
                continue
            key = json.dumps(e.key())
            if key in new_keys:
                continue
            new_keys.add(key)
            attrs_d: dict[str, Any] = dict(e.attrs)
            attrs_d.update({"key": key, "target": e.target, "hint": e.confidence})
            attrs = json.dumps(attrs_d, sort_keys=True, ensure_ascii=False)
            if key in old_edges:
                c.execute("UPDATE edges SET attrs_json=? WHERE id=?", (attrs, old_edges[key]))
                continue
            c.execute(
                "INSERT INTO edges(src_id, dst_id, rel, confidence, evidence, attrs_json) "
                "VALUES(?, NULL, ?, ?, ?, ?)",
                (src, e.rel, e.confidence or "unresolved", e.evidence, attrs),
            )
            stats.edges_added += 1
        for key, eid in old_edges.items():
            if key not in new_keys:
                c.execute("DELETE FROM edges WHERE id=?", (eid,))
                stats.edges_removed += 1

        # Props: replace for the unit's nodes.
        for i in range(0, len(ids), 500):
            chunk = ids[i : i + 500]
            marks = ",".join("?" * len(chunk))
            c.execute(f"DELETE FROM props WHERE node_id IN ({marks})", chunk)
        c.executemany(
            "INSERT INTO props(node_id, prop_key, value_text, is_override, origin_node_id, "
            "origin_uri) VALUES(?,?,?,?,NULL,?)",
            [
                (uri_to_id[p.node_uri], p.key, p.value, int(p.is_override), p.origin_uri)
                for p in ud.props
                if p.node_uri in uri_to_id
            ],
        )

    # --- counts -----------------------------------------------------------
    def counts(self) -> dict[str, Any]:
        c = self.conn
        kinds = {r[0]: r[1] for r in c.execute("SELECT kind, COUNT(*) FROM nodes GROUP BY kind")}
        conf = {
            r[0]: r[1]
            for r in c.execute("SELECT confidence, COUNT(*) FROM edges GROUP BY confidence")
        }
        unresolved = c.execute(
            "SELECT COUNT(*) FROM edges WHERE confidence='unresolved' "
            "AND COALESCE(json_extract(attrs_json, '$.external'), 0) = 0 "
            "AND COALESCE(json_extract(attrs_json, '$.derived'), 0) = 0"
        ).fetchone()[0]
        unindexed = c.execute(
            "SELECT COUNT(*) FROM nodes WHERE json_extract(attrs_json, '$.unindexed') = 1"
        ).fetchone()[0]
        return {
            "nodes": kinds,
            "edges": conf,
            "props": c.execute("SELECT COUNT(*) FROM props").fetchone()[0],
            "unresolved_refs": int(unresolved),
            "unindexed_files": int(unindexed),
        }
