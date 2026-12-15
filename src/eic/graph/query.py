"""Read-only graph queries behind scene-map, inspect, wiring, impact and read."""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Any

from eic.output import Finding

RANK = {
    "confirmed": 0,
    "likely": 1,
    "guess": 2,
    "dynamic_suspect": 3,
    "unindexed": 4,
    "unresolved": 5,
}
STRUCTURAL = {"CONTAINS", "ATTACHES"}
FOLDED_TYPES = {"Transform", "RectTransform", "CanvasRenderer"}
WIRING_RELS = ("BINDS_EVENT", "REFS_ASSET", "CALLS", "INHERITS")


class NotFound(LookupError):
    """No node matched the target."""


Row = sqlite3.Row


def weakest(a: str, b: str) -> str:
    """The less certain of two confidences."""
    return a if RANK.get(a, 5) >= RANK.get(b, 5) else b


def source_of(r: Row) -> str:
    """``path:start-end`` (or just the path)."""
    if r["line_start"]:
        return f"{r['source_path']}:{r['line_start']}-{r['line_end']}"
    return str(r["source_path"])


def attrs(r: Row) -> dict[str, Any]:
    """Decoded ``attrs_json``."""
    out: dict[str, Any] = json.loads(r["attrs_json"])
    return out


def node_by_id(conn: sqlite3.Connection, nid: int) -> Row | None:
    """One node row."""
    row: Row | None = conn.execute("SELECT * FROM nodes WHERE id=?", (nid,)).fetchone()
    return row


def find_nodes(conn: sqlite3.Connection, target: str) -> list[Row]:
    """Match ``target`` as a URI, a file path, a qualname, a hierarchy path or a name."""
    t = target.strip().replace("\\", "/")
    rows = conn.execute("SELECT * FROM nodes WHERE uri=?", (t,)).fetchall()
    if rows:
        return rows
    rows = conn.execute("SELECT * FROM nodes WHERE source_path=? AND kind='asset'", (t,)).fetchall()
    if rows:
        return rows
    rows = conn.execute(
        "SELECT * FROM nodes WHERE uri LIKE ? ESCAPE '\\' ORDER BY id", ("%::" + _esc(t),)
    ).fetchall()
    if rows:
        return rows
    rows = conn.execute(
        "SELECT * FROM nodes WHERE kind != 'asset' AND (uri LIKE ? ESCAPE '\\' "
        "OR uri LIKE ? ESCAPE '\\') ORDER BY id",
        ("%/" + _esc(t), "%." + _esc(t)),
    ).fetchall()
    if rows:
        return rows
    return conn.execute(
        "SELECT * FROM nodes WHERE name=? ORDER BY kind='asset', id", (t,)
    ).fetchall()


def _esc(s: str) -> str:
    return s.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def props_of(conn: sqlite3.Connection, nid: int) -> list[Row]:
    """Props of a node, overrides first."""
    return conn.execute(
        "SELECT * FROM props WHERE node_id=? ORDER BY is_override DESC, id", (nid,)
    ).fetchall()


def props_text(conn: sqlite3.Connection, nid: int) -> str:
    """``k=v, ...`` for a node."""
    return ", ".join(f"{p['prop_key']}={p['value_text']}" for p in props_of(conn, nid))


def out_edges(conn: sqlite3.Connection, nid: int, rels: tuple[str, ...] = ()) -> list[Row]:
    """Edges leaving ``nid``."""
    q = "SELECT * FROM edges WHERE src_id=?"
    args: list[Any] = [nid]
    if rels:
        q += f" AND rel IN ({','.join('?' * len(rels))})"
        args += rels
    return conn.execute(q + " ORDER BY id", args).fetchall()


def in_edges(conn: sqlite3.Connection, nid: int, rels: tuple[str, ...] = ()) -> list[Row]:
    """Edges arriving at ``nid``."""
    q = "SELECT * FROM edges WHERE dst_id=?"
    args: list[Any] = [nid]
    if rels:
        q += f" AND rel IN ({','.join('?' * len(rels))})"
        args += rels
    return conn.execute(q + " ORDER BY id", args).fetchall()


def describe_target(e: Row) -> str:
    """Text for an edge whose destination is not a node."""
    a = attrs(e)
    t = a.get("target", {})
    label = (
        t.get("event_method")
        or t.get("dynamic")
        or t.get("method")
        or t.get("type")
        or (f"guid:{t['guid']}" if "guid" in t else "")
        or (f"script_guid:{t['script_guid']}" if "script_guid" in t else "")
        or t.get("uri", "?")
    )
    if a.get("external"):
        name = a.get("external_name")
        recv = t.get("on_type") or t.get("receiver")
        if name and name != "builtin":
            return f"(external) {name}" + (f".{label}" if "event_method" in t else "")
        return f"(external) {recv + '.' if recv else ''}{label}"
    note = f" [{a['note']}]" if a.get("note") else ""
    return f"({e['confidence']}) {label}{note}"


def is_external(e: Row) -> bool:
    """True when the edge points outside the project."""
    return bool(attrs(e).get("external"))


# --- scene-map ------------------------------------------------------------------------
def scene_assets(conn: sqlite3.Connection, scene: str | None) -> list[Row]:
    """Scene asset nodes: Unity scenes (and, when named, prefabs), or any asset an adapter
    marks with ``scene: true`` (a Rojo project, an ``.rbxlx`` place, an Unreal map)."""
    rows = conn.execute(
        "SELECT * FROM nodes WHERE kind='asset' AND "
        "(json_extract(attrs_json, '$.ext') IN ('.unity', '.prefab') "
        "OR json_extract(attrs_json, '$.scene')) ORDER BY source_path"
    ).fetchall()
    if not scene:
        return [r for r in rows if attrs(r).get("ext") != ".prefab"]
    s = scene.replace("\\", "/")
    out = [
        r
        for r in rows
        if r["source_path"] == s
        or r["uri"] == s
        or PurePosixPath(r["source_path"]).stem == s
        or r["name"] == s
        or r["source_path"].endswith("/" + s)
    ]
    return out


def scene_map(conn: sqlite3.Connection, scene: str | None, depth: int) -> list[Finding]:
    """Hierarchy skeleton with folded default components."""
    assets = scene_assets(conn, scene)
    if not assets:
        raise NotFound(f"no scene matches {scene!r}" if scene else "no scenes in the index")
    findings: list[Finding] = []
    for a in assets:
        roots = [e["dst_id"] for e in out_edges(conn, a["id"], ("CONTAINS",)) if e["dst_id"]]
        stack = [(nid, 1) for nid in reversed(roots)]
        while stack:
            nid, d = stack.pop()
            r = node_by_id(conn, nid)
            if r is None or r["kind"] not in ("scene_node", "signal"):
                continue
            findings.append(_scene_finding(conn, r, a["source_path"]))
            if depth <= 0 or d < depth:
                kids = [e["dst_id"] for e in out_edges(conn, nid, ("CONTAINS",)) if e["dst_id"]]
                stack += [(k, d + 1) for k in reversed(kids)]
    return findings


def _scene_finding(conn: sqlite3.Connection, r: Row, scene_path: str) -> Finding:
    a = attrs(r)
    shown: list[str] = []
    folded = 0
    for e in out_edges(conn, r["id"], ("ATTACHES",)):
        c = node_by_id(conn, e["dst_id"]) if e["dst_id"] else None
        if c is None:
            continue
        ca = attrs(c)
        has_props = bool(props_of(conn, c["id"]))
        if c["name"] in FOLDED_TYPES or (ca.get("class_id") != 114 and not has_props):
            folded += 1
        else:
            shown.append(c["name"])
    extra: dict[str, str] = {}
    if a.get("class_name"):
        extra["class"] = str(a["class_name"])
    if shown or folded or not a.get("class_name"):
        comps = ", ".join(shown) if shown else "-"
        extra["components"] = comps + (f" (+{folded} folded)" if folded else "")
    if a.get("prefab_instance"):
        extra["prefab"] = "instance"
    f = Finding(
        f"{scene_path}::{a.get('path', r['name'])}",
        r["uri"],
        source_of(r),
        overrides=props_text(conn, r["id"]),
        extra=extra,
    )
    return f


# --- inspect --------------------------------------------------------------------------
def inspect_node(conn: sqlite3.Connection, r: Row) -> list[Finding]:
    """The node, its components, script links, events and references (L2)."""
    a = attrs(r)
    extra: dict[str, str] = {"kind": r["kind"]}
    for key in ("symbol_kind", "signature", "type", "guid", "namespace"):
        if a.get(key):
            extra[key] = str(a[key])
    if a.get("bases"):
        extra["bases"] = ", ".join(a["bases"])
    findings = [
        Finding(r["name"], r["uri"], source_of(r), overrides=props_text(conn, r["id"]), extra=extra)
    ]
    targets = [r]
    if r["kind"] == "scene_node":
        for e in out_edges(conn, r["id"], ("ATTACHES",)):
            c = node_by_id(conn, e["dst_id"]) if e["dst_id"] else None
            if c is None:
                continue
            targets.append(c)
            ce: dict[str, str] = {"kind": "component"}
            for s in out_edges(conn, c["id"], ("REFS_ASSET",)):
                if attrs(s).get("target", {}).get("script_guid"):
                    ce["script"] = _edge_dst_text(conn, s)
            findings.append(
                Finding(
                    c["name"],
                    c["uri"],
                    source_of(c),
                    "confirmed",
                    "ATTACHES",
                    props_text(conn, c["id"]),
                    ce,
                )
            )
    elif r["kind"] == "symbol" and a.get("symbol_kind") != "method":
        methods = [
            node_by_id(conn, e["dst_id"])
            for e in out_edges(conn, r["id"], ("CONTAINS",))
            if e["dst_id"]
        ]
        names = [m["name"] for m in methods if m is not None]
        if names:
            findings[0].extra["members"] = ", ".join(names)
    for t in targets:
        for e in out_edges(conn, t["id"], ("BINDS_EVENT", "REFS_ASSET")):
            if attrs(e).get("target", {}).get("script_guid") and "event_method" not in attrs(e).get(
                "target", {}
            ):
                continue
            findings.append(_edge_finding(conn, e, outgoing=True))
    return findings


def _edge_dst_text(conn: sqlite3.Connection, e: Row) -> str:
    if e["dst_id"]:
        d = node_by_id(conn, e["dst_id"])
        if d is not None:
            return str(d["uri"])
    return describe_target(e)


def _edge_finding(conn: sqlite3.Connection, e: Row, outgoing: bool) -> Finding:
    other_id = e["dst_id"] if outgoing else e["src_id"]
    other = node_by_id(conn, other_id) if other_id else None
    arrow = "->" if outgoing else "<-"
    name = f"{e['rel']} {arrow}"
    a = attrs(e)
    src = node_by_id(conn, e["src_id"])
    ev = f"{e['rel']} from {src['uri'] if src else e['src_id']}"
    if e["evidence"]:
        ev += f" ({e['evidence']})"
    extra: dict[str, str] = {}
    if a.get("candidates"):
        extra["candidates"] = str(a["candidates"])
    if other is None:
        return Finding(name, describe_target(e), "", e["confidence"], ev, extra=extra)
    return Finding(
        name,
        other["uri"],
        source_of(other),
        e["confidence"],
        ev,
        props_text(conn, other["id"]) if other["kind"] != "symbol" else "",
        extra,
    )


# --- wiring ---------------------------------------------------------------------------
def wiring(conn: sqlite3.Connection, rows: list[Row]) -> tuple[list[Finding], int]:
    """Edges into and out of the targets (and their members), excluding structure."""
    ids: set[int] = set()
    for r in rows:
        ids.add(int(r["id"]))
        if r["kind"] == "asset":
            ids |= {
                int(x["id"])
                for x in conn.execute(
                    "SELECT id FROM nodes WHERE source_path=?", (r["source_path"],)
                )
            }
        elif r["kind"] == "scene_node":
            ids |= {
                int(e["dst_id"]) for e in out_edges(conn, r["id"], ("ATTACHES",)) if e["dst_id"]
            }
        elif r["kind"] == "symbol":
            ids |= _descendants(conn, int(r["id"]))
    found: list[tuple[int, Finding]] = []
    hidden = 0
    seen: set[int] = set()
    for nid in sorted(ids):
        for e in out_edges(conn, nid, WIRING_RELS):
            if e["id"] in seen:
                continue
            seen.add(e["id"])
            if e["dst_id"] in ids:
                continue
            if is_external(e):
                hidden += 1
                continue
            found.append((RANK.get(e["confidence"], 5), _edge_finding(conn, e, True)))
        for e in in_edges(conn, nid, WIRING_RELS):
            if e["id"] in seen or e["src_id"] in ids:
                continue
            seen.add(e["id"])
            found.append((RANK.get(e["confidence"], 5), _edge_finding(conn, e, False)))
    found.sort(key=lambda x: x[0])
    return [f for _, f in found], hidden


def _descendants(conn: sqlite3.Connection, nid: int) -> set[int]:
    out: set[int] = set()
    todo = [nid]
    while todo:
        n = todo.pop()
        for e in out_edges(conn, n, ("CONTAINS",)):
            if e["dst_id"] and e["dst_id"] not in out:
                out.add(int(e["dst_id"]))
                todo.append(int(e["dst_id"]))
    return out


# --- impact ---------------------------------------------------------------------------
@dataclass
class _Hit:
    conf: str
    depth: int
    evidence: str
    direct: bool = False


def impact(conn: sqlite3.Connection, seeds: list[Row], depth: int) -> list[Finding]:
    """Reverse-dependency walk; one finding per affected file outside the seeds."""
    best: dict[int, _Hit] = {int(s["id"]): _Hit("confirmed", 0, "seed") for s in seeds}
    queue = list(best)
    while queue:
        nid = queue.pop(0)
        hit = best[nid]
        for e in in_edges(conn, nid):
            if e["rel"] == "CONTAINS":
                src = node_by_id(conn, e["src_id"])
                if (
                    src is not None
                    and src["kind"] == "asset"
                    and src["source_path"].endswith(".cs")
                ):
                    continue  # a script file node adds nothing
            step = 0 if e["rel"] in STRUCTURAL else 1
            d = hit.depth + step
            if depth > 0 and d > depth:
                continue
            conf = hit.conf if e["rel"] in STRUCTURAL else weakest(hit.conf, e["confidence"])
            src_id = int(e["src_id"])
            old = best.get(src_id)
            if old is not None and (RANK[old.conf], old.depth) <= (RANK[conf], d):
                continue
            if e["rel"] in STRUCTURAL:
                ev = hit.evidence
            else:
                src = node_by_id(conn, src_id)
                here = node_by_id(conn, nid)
                ev = f"{e['rel']} {src['uri'] if src else src_id} -> {here['uri'] if here else nid}"
            best[src_id] = _Hit(conf, d, ev, e["rel"] not in STRUCTURAL)
            queue.append(src_id)
    seed_files = {s["source_path"] for s in seeds}
    files: dict[str, list[tuple[Row, _Hit]]] = {}
    for nid, hit in best.items():
        r = node_by_id(conn, nid)
        if r is None or r["source_path"] in seed_files:
            continue
        files.setdefault(r["source_path"], []).append((r, hit))
    out: list[tuple[tuple[int, int, str], Finding]] = []
    for path, hits in files.items():
        hits.sort(key=lambda x: (not x[1].direct, RANK[x[1].conf], x[1].depth, x[0]["id"]))
        top = min((h[1] for h in hits), key=lambda h: (RANK[h.conf], h.depth))
        nodes = [h[0]["uri"] for h in hits if h[0]["kind"] != "asset"][:3]
        ext = PurePosixPath(path).suffix
        kind = {".unity": "scene", ".prefab": "prefab", ".cs": "script"}.get(ext, "asset")
        asset = conn.execute(
            "SELECT uri FROM nodes WHERE source_path=? AND kind='asset'", (path,)
        ).fetchone()
        f = Finding(
            path,
            asset["uri"] if asset else nodes[0],
            path,
            top.conf,
            top.evidence,
            extra={"kind": kind, "depth": str(top.depth), "nodes": "; ".join(nodes)},
        )
        out.append(((RANK[top.conf], top.depth, path), f))
    out.sort(key=lambda x: x[0])
    return [f for _, f in out]
