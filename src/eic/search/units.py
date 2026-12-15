"""Semantic unit texts (requirements 5.3): one short text per node for FTS and embeddings.

Code units carry the signature, relations and a capped body excerpt; scene units carry the
hierarchy path, components, changed property names and event targets; errors carry the kind
and normalised stack. The texts live in the index only and are never printed by L0-L2.
"""

from __future__ import annotations

import json
import re
import sqlite3
from collections import defaultdict
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from eic.adapters.base import read_text, safe_path, sha256_text

BODY_LINES = 60
BODY_CHARS = 2000
REL_CAP = 15
_CAMEL = re.compile(r"[A-Z]+(?=[A-Z][a-z])|[A-Z]?[a-z]+|[A-Z]+|\d+")
_REL_LABEL = {
    "CALLS": "calls",
    "BINDS_EVENT": "events",
    "REFS_ASSET": "refs",
    "INHERITS": "inherits",
    "IMPORTS": "imports",
    "ATTACHES": "components",
    "OVERRIDES": "overrides",
}


def split_ident(name: str) -> str:
    """``PlayerController.ApplyDamage`` -> ``player controller apply damage``."""
    return " ".join(w.lower() for w in _CAMEL.findall(name))


def unit_hash(text: str) -> str:
    """Hash of a unit text (decides whether FTS rows and vectors are rebuilt)."""
    return sha256_text(text)


def _chunks(ids: list[int], size: int = 500) -> Iterable[list[int]]:
    for i in range(0, len(ids), size):
        yield ids[i : i + size]


def _label(row: sqlite3.Row | None, attrs: dict[str, Any]) -> str:
    if row is None:
        t = attrs.get("target", {})
        return str(
            t.get("event_method")
            or t.get("dynamic")
            or t.get("method")
            or t.get("type")
            or t.get("uri")
            or ""
        )
    a = json.loads(row["attrs_json"])
    owner = a.get("owner")
    return f"{owner}.{row['name']}" if owner else str(row["name"])


class _Bodies:
    """Reads source files once per refresh."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.cache: dict[str, list[str] | None] = {}

    def excerpt(self, rel: str, start: int, end: int) -> str:
        if rel not in self.cache:
            try:
                p = safe_path(self.root, rel)
                self.cache[rel] = read_text(p)[0].splitlines() if p.is_file() else None
            except (OSError, ValueError):
                self.cache[rel] = None
        lines = self.cache[rel]
        if not lines or start <= 0:
            return ""
        end = min(end or start, start + BODY_LINES - 1)
        body = "\n".join(s.strip() for s in lines[start - 1 : end] if s.strip())
        return body[:BODY_CHARS]


def unit_texts(
    conn: sqlite3.Connection, root: Path, node_ids: list[int] | None = None
) -> dict[int, str]:
    """Build the unit text of each node in ``node_ids`` (all nodes when None)."""
    if node_ids is None:
        node_ids = [int(r[0]) for r in conn.execute("SELECT id FROM nodes ORDER BY id")]
    bodies = _Bodies(root)
    out: dict[int, str] = {}
    for chunk in _chunks(sorted(set(node_ids))):
        marks = ",".join("?" * len(chunk))
        rows = conn.execute(f"SELECT * FROM nodes WHERE id IN ({marks})", chunk).fetchall()
        rels: dict[int, dict[str, list[str]]] = defaultdict(lambda: defaultdict(list))
        for e in conn.execute(
            f"SELECT e.src_id, e.rel, e.attrs_json, d.name, d.attrs_json AS d_attrs, d.id AS d_id "
            f"FROM edges e LEFT JOIN nodes d ON d.id = e.dst_id "
            f"WHERE e.src_id IN ({marks}) AND e.rel != 'CONTAINS' ORDER BY e.id",
            chunk,
        ):
            ea = json.loads(e["attrs_json"])
            if ea.get("derived"):
                continue
            if e["d_id"] is not None:
                da = json.loads(e["d_attrs"])
                label = f"{da['owner']}.{e['name']}" if da.get("owner") else str(e["name"])
            else:
                label = _label(None, ea)
            if label:
                rels[int(e["src_id"])][e["rel"]].append(label)
        props: dict[int, list[str]] = defaultdict(list)
        for p in conn.execute(
            f"SELECT node_id, prop_key, value_text FROM props WHERE node_id IN ({marks}) "
            "ORDER BY id",
            chunk,
        ):
            props[int(p["node_id"])].append(f"{p['prop_key']}={str(p['value_text'])[:40]}")
        for r in rows:
            out[int(r["id"])] = _text(
                r, rels.get(int(r["id"]), {}), props.get(int(r["id"]), []), bodies
            )
    return out


def _text(r: sqlite3.Row, rels: dict[str, list[str]], props: list[str], bodies: _Bodies) -> str:
    a: dict[str, Any] = json.loads(r["attrs_json"])
    kind = r["kind"]
    name = str(r["name"])
    lines: list[str] = []
    if kind == "symbol":
        sk = a.get("symbol_kind", "symbol")
        qual = a.get("qualname") or (f"{a['owner']}.{name}" if a.get("owner") else name)
        lines.append(f"{sk} {qual}")
        if a.get("signature"):
            lines.append(f"signature: {a['signature']}")
        if a.get("bases"):
            lines.append("bases: " + ", ".join(a["bases"]))
        if a.get("namespace"):
            lines.append(f"namespace: {a['namespace']}")
    elif kind == "scene_node":
        lines.append(f"scene object {a.get('path', name)} in {r['source_path']}")
    elif kind == "component":
        lines.append(f"component {name} in {r['source_path']}")
    elif kind == "asset":
        lines.append(f"asset {name} {a.get('ext', '')} {r['source_path']}")
    elif kind == "error":
        lines.append(f"error {a.get('error_kind', '')}: {a.get('message', name)}")
        if a.get("stack"):
            lines.append(f"stack: {a['stack']}")
    else:
        lines.append(f"{kind} {name}")
        for key in ("summary", "class", "graph", "event"):
            if a.get(key):
                lines.append(f"{key}: {a[key]}")
    lines.append(f"words: {split_ident(name)}")
    lines.append(f"file: {r['source_path']}")
    for rel, labels in sorted(rels.items()):
        uniq = list(dict.fromkeys(labels))[:REL_CAP]
        lines.append(f"{_REL_LABEL.get(rel, rel.lower())}: " + ", ".join(uniq))
    if props:
        lines.append("props: " + ", ".join(props[:REL_CAP]))
    if kind == "symbol" and r["line_start"]:
        body = bodies.excerpt(str(r["source_path"]), int(r["line_start"]), int(r["line_end"]))
        if body:
            lines.append(body)
    return "\n".join(lines)
