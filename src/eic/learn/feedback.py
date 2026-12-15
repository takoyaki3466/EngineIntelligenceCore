"""Feedback (requirements 8.1): explicit labels and automatically observed proxies.

Observed per session, without storing query text or source:
- L3 promotion: a node returned by a query is later opened with ``read`` or ``patch``.
- Retry: another query in the same session within RETRY_S seconds.
- Error convergence: the error count seen by ``errors`` after a ``debug`` query went down.
"""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime
from typing import Any

from eic.store.db import now_iso

RETRY_S = 60
SEARCH_INTENTS = ("locate", "inspect", "debug", "impact", "search", "prepare")


def _ts(text: str) -> float:
    try:
        return datetime.fromisoformat(text).timestamp()
    except ValueError:
        return 0.0


def is_retry(conn: sqlite3.Connection, session: str, intent: str, now: str) -> bool:
    """True when a search query of ``session`` ran less than RETRY_S seconds ago."""
    if not session or intent not in SEARCH_INTENTS:
        return False
    marks = ",".join("?" * len(SEARCH_INTENTS))
    row = conn.execute(
        f"SELECT created_at FROM query_logs WHERE session_id=? AND intent IN ({marks}) "
        "ORDER BY id DESC LIMIT 1",
        (session, *SEARCH_INTENTS),
    ).fetchone()
    return row is not None and 0 <= _ts(now) - _ts(str(row[0])) <= RETRY_S


def mark_opened(conn: sqlite3.Connection, session: str, ids: list[int]) -> int:
    """Record ``ids`` (opened by read/patch) on the session's earlier queries that returned
    them. Returns the number of query rows updated."""
    if not session or not ids:
        return 0
    marks = ",".join("?" * len(SEARCH_INTENTS))
    n = 0
    for r in conn.execute(
        f"SELECT id, returned_ids_json, l3_opened_ids_json FROM query_logs "
        f"WHERE session_id=? AND intent IN ({marks})",
        (session, *SEARCH_INTENTS),
    ).fetchall():
        returned = set(json.loads(r[1]))
        hit = [i for i in ids if i in returned]
        if not hit:
            continue
        opened = list(dict.fromkeys(json.loads(r[2]) + hit))
        conn.execute(
            "UPDATE query_logs SET l3_opened_ids_json=? WHERE id=?", (json.dumps(opened), r[0])
        )
        n += 1
    return n


def record(
    conn: sqlite3.Connection, session: str, useful: list[str], failed: bool
) -> dict[str, Any]:
    """Store an explicit ``eic feedback`` label."""
    fb = {"useful": useful, "failed": failed}
    conn.execute(
        "INSERT INTO query_logs(session_id, intent, route_used, returned_ids_json, "
        "l3_opened_ids_json, retried, latency_ms, feedback_json, created_at) "
        "VALUES(?,?,?,?,?,0,0,?,?)",
        (session, "feedback", "feedback", "[]", "[]", json.dumps(fb), now_iso()),
    )
    return fb


def summary(conn: sqlite3.Connection, session: str = "") -> dict[str, Any]:
    """Aggregate proxies over all sessions (or one)."""
    where = "WHERE session_id=?" if session else ""
    args: tuple[str, ...] = (session,) if session else ()
    cur = conn.execute(
        f"SELECT session_id, intent, l3_opened_ids_json, retried, latency_ms, feedback_json "
        f"FROM query_logs {where} ORDER BY id",
        args,
    )
    cols = [d[0] for d in cur.description]
    rows = [dict(zip(cols, r, strict=True)) for r in cur.fetchall()]
    queries = [r for r in rows if r["intent"] in SEARCH_INTENTS]
    promoted = sum(1 for r in queries if json.loads(r["l3_opened_ids_json"]))
    retried = sum(int(r["retried"]) for r in queries)
    useful = failed = 0
    debug_sessions: dict[str, int | None] = {}
    converged = 0
    for r in rows:
        fb: dict[str, Any] = json.loads(r["feedback_json"] or "{}")
        if r["intent"] == "feedback":
            useful += len(fb.get("useful", []))
            failed += 1 if fb.get("failed") else 0
            continue
        count = fb.get("error_count")
        sid = r["session_id"]
        if r["intent"] == "debug" and isinstance(count, int):
            debug_sessions.setdefault(sid, count)
        elif r["intent"] == "errors" and isinstance(count, int) and sid in debug_sessions:
            before = debug_sessions[sid]
            if before is not None and count < before:
                converged += 1
                debug_sessions[sid] = None  # count each session once
    n = len(queries)
    lat = [float(r["latency_ms"]) for r in queries]
    return {
        "queries": n,
        "l3_promotion_rate": round(promoted / n, 3) if n else 0.0,
        "retry_rate": round(retried / n, 3) if n else 0.0,
        "debug_sessions": len(debug_sessions),
        "error_convergence": round(converged / len(debug_sessions), 3) if debug_sessions else 0.0,
        "useful_labels": useful,
        "failed_labels": failed,
        "avg_latency_ms": round(sum(lat) / n, 2) if n else 0.0,
    }
