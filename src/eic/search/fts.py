"""FTS5 (trigram) index over unit texts: incremental refresh and the L signal."""

from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass, field
from pathlib import Path

from eic.logs import get_logger
from eic.search.units import unit_hash, unit_texts

FTS_ROWS = 300
_TERM = re.compile(
    r"[A-Za-z0-9_][A-Za-z0-9_.:/\-]*"  # identifiers, paths, URIs
    r"|[ァ-ヺー]+"  # katakana runs
    r"|[一-鿿々]+"  # kanji runs
)


@dataclass
class RefreshResult:
    """What one FTS refresh did."""

    rebuilt: int = 0
    removed: int = 0
    changed_ids: list[int] = field(default_factory=list)


def affected_ids(conn: sqlite3.Connection, units: list[str]) -> list[int]:
    """Nodes in ``units`` plus their one-hop neighbours (their texts name each other)."""
    ids: set[int] = set()
    for i in range(0, len(units), 500):
        chunk = units[i : i + 500]
        marks = ",".join("?" * len(chunk))
        ids |= {
            int(r[0])
            for r in conn.execute(f"SELECT id FROM nodes WHERE source_path IN ({marks})", chunk)
        }
    own = sorted(ids)
    for i in range(0, len(own), 500):
        part = own[i : i + 500]
        pm = ",".join("?" * len(part))
        for r in conn.execute(
            f"SELECT src_id, dst_id FROM edges WHERE dst_id IN ({pm}) OR src_id IN ({pm})",
            part + part,
        ):
            ids.add(int(r[0]))
            if r[1] is not None:
                ids.add(int(r[1]))
    return sorted(ids)


def refresh(
    conn: sqlite3.Connection, root: Path, units: list[str] | None, extra: list[int] | None = None
) -> RefreshResult:
    """Rebuild unit texts for ``units`` (all when None) and ``extra`` node ids; rows whose
    hash is unchanged stay."""
    res = RefreshResult()
    ids = None if units is None else sorted(set(affected_ids(conn, units)) | set(extra or []))
    texts = unit_texts(conn, root, ids)
    old = {
        int(r[0]): str(r[1]) for r in conn.execute("SELECT node_id, unit_hash FROM search_units")
    }
    for nid, text in texts.items():
        h = unit_hash(text)
        if old.get(nid) == h:
            continue
        conn.execute(
            "INSERT INTO search_units(node_id, unit_hash, unit_text) VALUES(?,?,?) "
            "ON CONFLICT(node_id) DO UPDATE SET unit_hash=excluded.unit_hash, "
            "unit_text=excluded.unit_text",
            (nid, h, text),
        )
        conn.execute("DELETE FROM nodes_fts WHERE rowid=?", (nid,))
        row = conn.execute("SELECT uri, name FROM nodes WHERE id=?", (nid,)).fetchone()
        conn.execute(
            "INSERT INTO nodes_fts(rowid, uri, name, unit_text) VALUES(?,?,?,?)",
            (nid, row[0], row[1], text),
        )
        res.changed_ids.append(nid)
    res.rebuilt = len(res.changed_ids)
    cur = conn.execute("DELETE FROM search_units WHERE node_id NOT IN (SELECT id FROM nodes)")
    res.removed = cur.rowcount
    conn.execute("DELETE FROM nodes_fts WHERE rowid NOT IN (SELECT id FROM nodes)")
    return res


def query_terms(text: str) -> list[str]:
    """Search terms: identifiers/paths, katakana and kanji runs (hiragana is dropped)."""
    out: list[str] = []
    for m in _TERM.finditer(text):
        t = m.group(0).strip(".:/-")
        if not t:
            continue
        if t.isascii() and len(t) < 2:
            continue
        if t.lower() not in (o.lower() for o in out):
            out.append(t)
    return out


def _quote(term: str) -> str:
    return '"' + term.replace('"', '""') + '"'


def search(conn: sqlite3.Connection, text: str) -> dict[int, float]:
    """L signal in [0, 1]: bm25 for terms of 3+ chars, LIKE for shorter ones."""
    terms = query_terms(text)
    if not terms:
        return {}
    longs = [t for t in terms if len(t) >= 3]
    shorts = [t for t in terms if len(t) < 3]
    bm: dict[int, float] = {}
    if longs:
        match = " OR ".join(_quote(t) for t in longs)
        try:
            rows = conn.execute(
                "SELECT rowid, bm25(nodes_fts, 1.0, 5.0, 1.0) AS s FROM nodes_fts "
                "WHERE nodes_fts MATCH ? ORDER BY s LIMIT ?",
                (match, FTS_ROWS),
            ).fetchall()
        except sqlite3.OperationalError as e:
            get_logger().warning("fts search failed: %s", e)
            rows = []
        for r in rows:
            bm[int(r[0])] = -float(r[1])
    best = max(bm.values(), default=0.0)
    hits: dict[int, int] = {}
    for t in shorts:
        esc = t.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        for r in conn.execute(
            "SELECT node_id FROM search_units WHERE unit_text LIKE ? ESCAPE '\\' LIMIT ?",
            (f"%{esc}%", FTS_ROWS),
        ):
            hits[int(r[0])] = hits.get(int(r[0]), 0) + 1
    out: dict[int, float] = {}
    n = len(longs) + len(shorts)
    for nid in set(bm) | set(hits):
        b = (bm.get(nid, 0.0) / best) if best > 0 else (1.0 if nid in bm else 0.0)
        out[nid] = (len(longs) * b + hits.get(nid, 0)) / n
    return out
