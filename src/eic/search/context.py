"""L0-L2 context levels (requirements 6.1) and the standard format for ``eic query``.

No level copies source lines: L3 is only available through ``eic read``.
"""

from __future__ import annotations

import json
import sqlite3
from collections import Counter
from pathlib import PurePosixPath
from typing import Any

from eic.graph import query as q
from eic.output import Finding, Report
from eic.search.score import Candidate, QueryResult

LEVELS = ("L0", "L1", "L2")
PER_FILE = 3
SCENE_EXTS = {".unity", ".rbxlx", ".umap"}


def label(r: sqlite3.Row) -> str:
    """Human name of a node: ``Owner.Method``, ``Scene.unity::Path`` or the name."""
    a = q.attrs(r)
    if r["kind"] == "symbol" and a.get("owner"):
        return f"{a['owner']}.{r['name']}"
    if r["kind"] in ("scene_node", "component") and a.get("path"):
        return f"{PurePosixPath(r['source_path']).name}::{a['path']}"
    return str(r["name"])


def source(r: sqlite3.Row) -> str:
    """``path:lines``; an error points at the location it was reported for."""
    if r["kind"] == "error":
        a = q.attrs(r)
        return f"{a['file']}:{a.get('line', 0)}" if a.get("file") else ""
    return q.source_of(r)


def overview(conn: sqlite3.Connection, engine: str, version: str) -> list[str]:
    """L0 summary lines: engine, subsystems, scenes."""
    lines = [f"engine: {engine} {version}".rstrip()]
    subs: Counter[str] = Counter()
    for r in conn.execute("SELECT source_path FROM nodes WHERE kind != 'error'"):
        parts = PurePosixPath(r[0]).parts
        subs["/".join(parts[:2]) if len(parts) > 2 else (parts[0] if parts else "")] += 1
    top = ", ".join(f"{k} ({v})" for k, v in subs.most_common(8) if k)
    lines.append(f"subsystems: {top or '-'}")
    scenes = [
        r["source_path"]
        for r in conn.execute("SELECT * FROM nodes WHERE kind='asset' ORDER BY source_path")
        if q.attrs(r).get("ext") in SCENE_EXTS or q.attrs(r).get("scene")
    ]
    lines.append("scenes: " + (", ".join(scenes[:20]) if scenes else "-"))
    return lines


def _l2(conn: sqlite3.Connection, r: sqlite3.Row, f: Finding) -> None:
    a = q.attrs(r)
    for key in ("signature", "symbol_kind", "type"):
        if a.get(key):
            f.extra[key] = str(a[key])
    if a.get("bases"):
        f.extra["bases"] = ", ".join(a["bases"])
    f.overrides = q.props_text(conn, int(r["id"]))
    if r["kind"] == "symbol" and a.get("symbol_kind") != "method":
        members = [
            m["name"]
            for e in q.out_edges(conn, int(r["id"]), ("CONTAINS",))
            if e["dst_id"] and (m := q.node_by_id(conn, int(e["dst_id"]))) is not None
        ]
        if members:
            f.extra["members"] = ", ".join(members[:20])
    if r["kind"] == "scene_node":
        comps = [
            c["name"]
            for e in q.out_edges(conn, int(r["id"]), ("ATTACHES",))
            if e["dst_id"] and (c := q.node_by_id(conn, int(e["dst_id"]))) is not None
        ]
        if comps:
            f.extra["components"] = ", ".join(comps)
    wiring: list[str] = []
    for e in q.out_edges(conn, int(r["id"]), ("BINDS_EVENT",)):
        wiring.append(f"-> {q._edge_dst_text(conn, e)} ({e['confidence']})")
    for e in q.in_edges(conn, int(r["id"]), ("BINDS_EVENT",)):
        s = q.node_by_id(conn, int(e["src_id"]))
        wiring.append(f"<- {s['uri'] if s else e['src_id']} ({e['confidence']})")
    if wiring:
        f.extra["wiring"] = "; ".join(wiring[:8])
    errs: list[str] = []
    for e in q.in_edges(conn, int(r["id"])):
        s = q.node_by_id(conn, int(e["src_id"]))
        if s is not None and s["kind"] == "error":
            sa = q.attrs(s)
            errs.append(f"{sa.get('error_kind', 'error')} x{sa.get('count', 1)}: {s['name']}")
    if errs:
        f.extra["errors"] = "; ".join(errs[:5])


def build_report(
    conn: sqlite3.Connection,
    res: QueryResult,
    level: str,
    limit: int,
    engine: str = "",
    version: str = "",
) -> tuple[Report, list[int]]:
    """Turn ranked candidates into a Report at ``level``; returns it and the shown node ids."""
    report = Report(f"query {res.text}", res.route_text())
    if level == "L0":
        report.summary = overview(conn, engine, version)
    per_file: Counter[str] = Counter()
    hidden_by_file: Counter[str] = Counter()
    shown: list[tuple[Candidate, sqlite3.Row]] = []
    for c in res.candidates:
        r = q.node_by_id(conn, c.nid)
        if r is None:
            continue
        if per_file[r["source_path"]] >= PER_FILE:
            hidden_by_file[r["source_path"]] += 1
            continue
        per_file[r["source_path"]] += 1
        shown.append((c, r))
    total = len(shown)
    if limit > 0:
        shown = shown[:limit]
    for c, r in shown:
        if level == "L0":
            report.findings.append(Finding(label(r), r["uri"]))
            continue
        f = Finding(
            label(r),
            r["uri"],
            source(r),
            c.confidence,
            "; ".join(c.evidence),
            extra={"kind": r["kind"], "score": f"{c.score:.2f}"},
        )
        if q.attrs(r).get("unindexed"):
            f.confidence = "unindexed"
        if level == "L2":
            _l2(conn, r, f)
        report.findings.append(f)
    _next(conn, report, res, [r for _, r in shown], total, limit, hidden_by_file, level)
    return report, [int(r["id"]) for _, r in shown]


def _next(
    conn: sqlite3.Connection,
    report: Report,
    res: QueryResult,
    rows: list[sqlite3.Row],
    total: int,
    limit: int,
    hidden: Counter[str],
    level: str,
) -> None:
    if limit > 0 and total > limit:
        report.next.append(f"{total - limit} more not shown (use --limit N)")
    for path, n in hidden.most_common(3):
        report.next.append(f"{n} more in {path} (eic query {path!r} or eic wiring)")
    unresolved = 0
    for r in rows[:5]:
        for e in q.out_edges(conn, int(r["id"])):
            a: dict[str, Any] = json.loads(e["attrs_json"])
            if e["confidence"] == "unresolved" and not a.get("external") and not a.get("derived"):
                unresolved += 1
    if unresolved:
        report.next.append(
            f"{unresolved} unresolved references from the top results (eic wiring <target>)"
        )
    unindexed = [r["source_path"] for r in rows if q.attrs(r).get("unindexed")]
    if unindexed:
        report.next.append("unindexed (no structure extracted): " + ", ".join(unindexed[:5]))
    if rows:
        top = next((r for r in rows if r["kind"] != "error"), rows[0])
        if level != "L2":
            report.next.append(f"eic query {res.text!r} --level L2 (details)")
        report.next.append(f"eic read {top['uri']} (L3 source)")
    elif res.semantic in ("off", "unavailable", "skipped"):
        report.next.append(
            "no match; try other words, --intent search, or enable embeddings in .eic/config.json"
        )
