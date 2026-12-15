"""Signals E/L/D/G/H, weights and ranking (requirements 5.1) behind ``eic query``."""

from __future__ import annotations

import json
import sqlite3
import subprocess
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from eic.config import weights_for
from eic.graph import query as q
from eic.search import embed, fts
from eic.search.router import Route, is_single_identifier, route

SEEDS = 5
REL_WEIGHT = {
    "BINDS_EVENT": 1.0,
    "CALLS": 0.8,
    "ATTACHES": 0.8,
    "REFS_ASSET": 0.7,
    "INHERITS": 0.7,
    "IMPORTS": 0.6,
    "OVERRIDES": 0.6,
    "CONTAINS": 0.5,
}
CONF_WEIGHT = {
    "confirmed": 1.0,
    "likely": 0.8,
    "guess": 0.5,
    "dynamic_suspect": 0.4,
    "unindexed": 0.3,
    "unresolved": 0.2,
}
DECAY = 0.6
SIGNAL_KEYS = {"E": "exact", "L": "lexical", "D": "semantic", "G": "graph", "H": "history"}


@dataclass
class Candidate:
    """One ranked node."""

    nid: int
    signals: dict[str, float] = field(default_factory=dict)
    score: float = 0.0
    confidence: str = "guess"
    evidence: list[str] = field(default_factory=list)

    def features(self) -> list[float]:
        return [self.signals.get(k, 0.0) for k in "ELDGH"]


@dataclass
class QueryResult:
    """Ranked candidates and how they were found."""

    text: str
    route: Route
    candidates: list[Candidate]
    semantic: str
    used: list[str]
    weights: dict[str, float]
    notes: list[str] = field(default_factory=list)
    latency_ms: float = 0.0

    def route_text(self) -> str:
        names = {"E": "exact", "L": "lexical", "D": "semantic", "G": "graph", "H": "history"}
        sig = "+".join(names[s] for s in self.used) or "none"
        return f"{self.route.intent} ({self.route.reason}): {sig} | semantic:{self.semantic}"


# --- E --------------------------------------------------------------------------------
def exact_signal(conn: sqlite3.Connection, text: str) -> dict[int, float]:
    """E in [0, 1]: URI/path/qualname/name equality (1.0), case-insensitive (0.8), prefix (0.5)."""
    out: dict[int, float] = {}

    def put(nid: int, v: float) -> None:
        out[nid] = max(out.get(nid, 0.0), v)

    t = text.strip()
    terms = [t] if is_single_identifier(t) else []
    terms += [x for x in fts.query_terms(t) if x.isascii() and len(x) >= 3 and x != t]
    for term in terms:
        for r in q.find_nodes(conn, term):
            put(int(r["id"]), 1.0)
        base = term.removesuffix("()")
        for r in conn.execute(
            "SELECT id, name FROM nodes WHERE name = ? COLLATE NOCASE LIMIT 200", (base,)
        ):
            put(int(r["id"]), 1.0 if r["name"] == base else 0.8)
        if len(base) >= 4:
            esc = base.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            for r in conn.execute(
                "SELECT id FROM nodes WHERE name LIKE ? ESCAPE '\\' LIMIT 200", (esc + "%",)
            ):
                put(int(r["id"]), 0.5)
    return out


# --- G --------------------------------------------------------------------------------
def graph_signal(
    conn: sqlite3.Connection, seeds: dict[int, float], reverse_only: bool, hops: int
) -> tuple[dict[int, float], dict[int, tuple[str, str]]]:
    """G in [0, 1] from seeds (seed strength x rel x confidence x decay^hops).

    Returns the scores and, per reached node, (weakest confidence on the path, evidence).
    """
    g: dict[int, float] = dict(seeds)
    how: dict[int, tuple[str, str]] = {}
    frontier = dict(seeds)
    conf_of: dict[int, str] = {n: "confirmed" for n in seeds}
    for _ in range(hops):
        nxt: dict[int, float] = {}
        for nid, strength in frontier.items():
            edges = list(q.in_edges(conn, nid))
            if not reverse_only:
                edges += list(q.out_edges(conn, nid))
            for e in edges:
                if q.is_external(e):
                    continue
                other = int(e["src_id"]) if e["dst_id"] == nid else e["dst_id"]
                if other is None or other == nid:
                    continue
                other = int(other)
                w = REL_WEIGHT.get(e["rel"], 0.5) * CONF_WEIGHT.get(e["confidence"], 0.2)
                v = strength * w * DECAY
                if v <= g.get(other, 0.0):
                    continue
                g[other] = v
                nxt[other] = v
                conf_of[other] = q.weakest(conf_of.get(nid, "confirmed"), e["confidence"])
                src = q.node_by_id(conn, nid)
                word = "to" if e["dst_id"] == nid else "from"
                how[other] = (
                    conf_of[other],
                    f"{e['rel']} {word} {src['uri'] if src else nid}",
                )
        frontier = nxt
        if not frontier:
            break
    return g, how


# --- H --------------------------------------------------------------------------------
def git_changed(root: Path) -> set[str]:
    """Project-relative paths changed since HEAD (empty outside git)."""
    try:
        top = subprocess.run(
            ["git", "-C", str(root), "rev-parse", "--show-toplevel"],
            capture_output=True,
            encoding="utf-8",
            check=True,
            timeout=5,
        ).stdout.strip()
        out = subprocess.run(
            ["git", "-C", str(root), "-c", "core.quotepath=off", "status", "--porcelain", "-z"],
            capture_output=True,
            encoding="utf-8",
            check=True,
            timeout=5,
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return set()
    top_p = Path(top).resolve()
    root_r = root.resolve()
    paths: set[str] = set()
    for item in out.split("\0"):
        if len(item) < 4:
            continue
        full = (top_p / item[3:]).resolve()
        if full.is_relative_to(root_r):
            rel = full.relative_to(root_r).as_posix()
            paths.add(rel[:-5] if rel.endswith(".meta") else rel)
    return paths


def history_signal(
    conn: sqlite3.Connection, root: Path, cfg: dict[str, Any], nids: list[int]
) -> dict[int, float]:
    """H in [0, 1]: 0.4 git-changed file + 0.3 linked to a recorded error + 0.3 marked useful."""
    if not nids:
        return {}
    changed = git_changed(root) if cfg.get("history", {}).get("git", True) else set()
    err_linked: set[int] = set()
    for r in conn.execute(
        "SELECT e.dst_id FROM edges e JOIN nodes s ON s.id = e.src_id "
        "WHERE s.kind = 'error' AND e.dst_id IS NOT NULL"
    ):
        err_linked.add(int(r[0]))
    useful: dict[str, int] = {}
    for r in conn.execute("SELECT feedback_json FROM query_logs WHERE feedback_json != '{}'"):
        try:
            fb = json.loads(r[0])
        except ValueError:
            continue
        for u in fb.get("useful", []):
            useful[str(u)] = useful.get(str(u), 0) + 1
    out: dict[int, float] = {}
    for nid in nids:
        r = q.node_by_id(conn, nid)
        if r is None:
            continue
        h = 0.0
        if r["source_path"] in changed:
            h += 0.4
        if nid in err_linked:
            h += 0.3
        if useful.get(r["uri"]):
            h += 0.3 * min(1.0, useful[r["uri"]] / 3)
        if h:
            out[nid] = h
    return out


# --- the pipeline ---------------------------------------------------------------------
def run_query(
    conn: sqlite3.Connection,
    root: Path,
    cfg: dict[str, Any],
    text: str,
    intent: str | None = None,
    backend: embed.Backend | None = None,
    weights: dict[str, float] | None = None,
) -> QueryResult:
    """Route, compute the signals, combine them with the intent's weights and rank."""
    t0 = time.perf_counter()
    rt = route(text, intent)
    w = weights or weights_for(cfg, rt.intent)
    plan = rt.always + rt.conditional
    used: list[str] = []
    sig: dict[str, dict[int, float]] = {}

    sig["E"] = exact_signal(conn, text)
    if sig["E"]:
        used.append("E")
    if "L" in plan and ("L" in rt.always or not sig["E"]):
        sig["L"] = fts.search(conn, text)
        if sig["L"]:
            used.append("L")
    has_exact = any(v >= 1.0 for v in sig["E"].values())

    semantic = "off"
    if backend is not None and "D" in plan:
        if has_exact and (is_single_identifier(text) or "D" not in rt.always):
            semantic = "skipped"
        else:
            try:
                qv = embed.query_vector(root, backend, embed.query_prefix(cfg) + text)
                sig["D"] = embed.similar(conn, qv, backend.model_id)
                semantic = "on"
                if sig["D"]:
                    used.append("D")
            except embed.EmbedUnavailable:
                semantic = "unavailable"
    elif backend is not None:
        semantic = "skipped"

    partial: dict[int, float] = {}
    for k in "ELD":
        wk = w[SIGNAL_KEYS[k]]
        for nid, v in sig.get(k, {}).items():
            partial[nid] = partial.get(nid, 0.0) + wk * v
    how: dict[int, tuple[str, str]] = {}
    if "G" in plan and partial:
        top = sorted(partial.items(), key=lambda x: -x[1])[:SEEDS]
        best = top[0][1] or 1.0
        seeds = {nid: v / best for nid, v in top}
        reverse = rt.intent == "impact"
        sig["G"], how = graph_signal(conn, seeds, reverse, 3 if reverse else 2)
        used.append("G")
    pool = set(partial) | set(sig.get("G", {}))
    if "H" in plan and pool:
        sig["H"] = history_signal(conn, root, cfg, sorted(pool))
        if sig["H"]:
            used.append("H")

    cands: list[Candidate] = []
    for nid in pool:
        c = Candidate(nid, {k: sig.get(k, {}).get(nid, 0.0) for k in "ELDGH" if sig.get(k)})
        c.score = sum(w[SIGNAL_KEYS[k]] * v for k, v in c.signals.items())
        c.confidence, c.evidence = _explain(c, how.get(nid))
        cands.append(c)
    cands.sort(key=lambda c: (-c.score, c.nid))
    used = [s for s in "ELDGH" if s in used]
    return QueryResult(
        text,
        rt,
        cands,
        semantic,
        used,
        w,
        latency_ms=round((time.perf_counter() - t0) * 1000, 2),
    )


def _explain(c: Candidate, path: tuple[str, str] | None) -> tuple[str, list[str]]:
    s = c.signals
    ev: list[str] = []
    if s.get("E", 0) >= 1.0:
        ev.append("exact match")
    elif s.get("E"):
        ev.append(f"name match {s['E']:.1f}")
    if s.get("L"):
        ev.append(f"lexical {s['L']:.2f}")
    if s.get("D"):
        ev.append(f"semantic {s['D']:.2f}")
    if path and s.get("G") and s.get("E", 0) < 1.0:
        ev.append(path[1])
    if s.get("H"):
        ev.append(f"history {s['H']:.1f}")
    if s.get("E", 0) >= 1.0:
        conf = "confirmed"
    elif path and s.get("G") and not s.get("L") and not s.get("D"):
        conf = path[0]
    elif s.get("E", 0) >= 0.8 or s.get("L", 0) >= 0.5:
        conf = "likely"
    else:
        conf = "guess"
    return conf, ev
