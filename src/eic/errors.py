"""Error normalisation and de-duplication (requirements 6.3).

Occurrences are grouped by kind + normalised message + normalised stack (numbers, addresses,
GUIDs and line numbers masked). Each group becomes one ``kind=error`` node linked to the code it
points at, so queries, L2 details and the H signal can use it.
"""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

from eic.adapters.base import EdgeSpec, NodeSpec, NormalizedError, UnitDelta, sha256_text
from eic.uri import make_uri

ERRORS_UNIT = "@errors"
MAX_FRAMES = 8
MAX_RELATED = 5
KIND_ALIASES = {
    "error": "error",
    "exception": "exception",
    "assert": "assert",
    "warning": "warning",
    "compile": "compile",
    "compiler": "compile",
    "fatal": "fatal",
}

_HEX = re.compile(r"\b0x[0-9a-fA-F]+\b")
_GUID = re.compile(
    r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b"
    r"|\b[0-9a-fA-F]{32}\b"
)
_NUM = re.compile(r"(?<![A-Za-z_])\d+(?:\.\d+)?")
_OFFSET = re.compile(r"\s*\[0x[0-9a-fA-F]+\]")
_LOC_COLON = re.compile(r"([\w.\-/\\: ]*?[\w.\-]+\.(?:cs|lua|luau|cpp|cc|h|hpp|py|js|ts)):(\d+)")
_LOC_PAREN = re.compile(r"([\w.\-/\\: ]*?[\w.\-]+\.(?:cpp|cc|h|hpp|cs))\((\d+)(?:,\d+)?\)")
_LEAD = re.compile(r"^(?:.*?[\s(])?(?:at|in)\s+")
_FRAME = re.compile(r"([A-Za-z_]\w*(?:[.:][A-Za-z_]\w*)+)\s*\(")
_ROOTS = ("Assets/", "Packages/", "Source/", "Plugins/", "src/", "Content/")


@dataclass
class ErrorGroup:
    """One de-duplicated error."""

    key: str
    kind: str
    message: str
    stack: str
    sample: str
    count: int = 0
    first: str = ""
    last: str = ""
    file: str = ""
    line: int = 0
    frames: list[str] = field(default_factory=list)


def normalize_message(msg: str) -> str:
    """First line of ``msg`` with numbers, hex and GUIDs masked."""
    first = msg.strip().splitlines()[0] if msg.strip() else ""
    first = _GUID.sub("<guid>", first)
    first = _HEX.sub("<hex>", first)
    return _NUM.sub("#", first)[:300]


def normalize_stack(stack: str) -> str:
    """Up to MAX_FRAMES frames with offsets, addresses and line numbers masked."""
    out: list[str] = []
    for raw in stack.splitlines():
        s = _OFFSET.sub("", raw.strip())
        if not s:
            continue
        s = _GUID.sub("<guid>", s)
        s = _HEX.sub("<hex>", s)
        s = re.sub(r":\d+\b", ":#", s)
        s = re.sub(r"\((\d+)(,\d+)?\)", "(#)", s)
        out.append(s)
        if len(out) >= MAX_FRAMES:
            break
    return "\n".join(out)


def error_key(kind: str, message: str, stack: str) -> str:
    """Stable id of a group."""
    raw = f"{kind}|{normalize_message(message)}|{normalize_stack(stack)}"
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:16]


def locations(text: str) -> list[tuple[str, int]]:
    """``(path, line)`` pairs found in a message or stack."""
    out: list[tuple[str, int]] = []
    for rx in (_LOC_COLON, _LOC_PAREN):
        for m in rx.finditer(text):
            path = _LEAD.sub("", m.group(1).strip()).replace("\\", "/")
            out.append((path, int(m.group(2))))
    return out


def frames(stack: str) -> list[str]:
    """Qualified names (``Class.Method``) in a stack."""
    out: list[str] = []
    for m in _FRAME.finditer(stack):
        name = m.group(1).replace(":", ".")
        if name not in out:
            out.append(name)
    return out[:MAX_FRAMES]


def dedup(errors: list[NormalizedError]) -> list[ErrorGroup]:
    """Group occurrences; newest groups first."""
    groups: dict[str, ErrorGroup] = {}
    for e in errors:
        kind = KIND_ALIASES.get(e.kind.lower(), e.kind.lower() or "error")
        key = error_key(kind, e.message, e.stack)
        g = groups.get(key)
        if g is None:
            sample = e.message.strip().splitlines()[0][:300] if e.message.strip() else ""
            g = groups[key] = ErrorGroup(
                key,
                kind,
                normalize_message(e.message),
                normalize_stack(e.stack),
                sample,
                frames=frames(e.stack),
            )
        g.count += max(1, e.count)
        if e.time and (not g.first or e.time < g.first):
            g.first = e.time
        if e.time and e.time > g.last:
            g.last = e.time
        if not g.file:
            if e.file:
                g.file, g.line = e.file.replace("\\", "/"), e.line
            else:
                locs = locations(e.message + "\n" + e.stack)
                if locs:
                    g.file, g.line = locs[0]
    return sorted(groups.values(), key=lambda g: (g.last, g.count), reverse=True)


def read_errors_jsonl(path: Path) -> list[NormalizedError]:
    """Read ``errors.jsonl`` lines: kind|type, message|condition, stack|stackTrace, time,
    file, line. Bad lines are skipped."""
    if not path.is_file():
        return []
    out: list[NormalizedError] = []
    for raw in path.read_text(encoding="utf-8-sig", errors="replace").splitlines():
        if not raw.strip():
            continue
        try:
            d = json.loads(raw)
        except ValueError:
            continue
        if not isinstance(d, dict):
            continue
        msg = str(d.get("message") or d.get("condition") or "")
        if not msg:
            continue
        try:
            line = int(d.get("line") or 0)
        except (TypeError, ValueError):
            line = 0
        out.append(
            NormalizedError(
                str(d.get("kind") or d.get("type") or "error"),
                msg,
                str(d.get("stack") or d.get("stackTrace") or ""),
                time=str(d.get("time") or ""),
                file=str(d.get("file") or ""),
                line=line,
                count=int(d.get("count") or 1) if str(d.get("count", "1")).isdigit() else 1,
            )
        )
    return out


# --- graph ------------------------------------------------------------------------------
def _project_path(conn: sqlite3.Connection, path: str) -> str | None:
    p = path.replace("\\", "/")
    if conn.execute("SELECT 1 FROM nodes WHERE source_path=? LIMIT 1", (p,)).fetchone():
        return p
    for root in _ROOTS:
        i = p.find(root)
        if i >= 0:
            cand = p[i:]
            if conn.execute("SELECT 1 FROM nodes WHERE source_path=? LIMIT 1", (cand,)).fetchone():
                return cand
    name = PurePosixPath(p).name
    rows = conn.execute(
        "SELECT DISTINCT source_path FROM nodes WHERE source_path LIKE ? ESCAPE '\\'",
        ("%/" + name.replace("%", "\\%").replace("_", "\\_"),),
    ).fetchall()
    return str(rows[0][0]) if len(rows) == 1 else None


def related(conn: sqlite3.Connection, g: ErrorGroup) -> list[tuple[str, str, str]]:
    """(uri, confidence, evidence) of nodes the error points at."""
    out: list[tuple[str, str, str]] = []
    locs = ([(g.file, g.line)] if g.file else []) + locations(g.sample + "\n" + g.stack)
    for path, line in locs:
        rel = _project_path(conn, path)
        if rel is None:
            continue
        row = conn.execute(
            "SELECT uri FROM nodes WHERE source_path=? AND kind='symbol' AND line_start<=? "
            "AND line_end>=? AND line_start>0 ORDER BY line_end-line_start LIMIT 1",
            (rel, line, line),
        ).fetchone()
        if row is None:
            row = conn.execute(
                "SELECT uri FROM nodes WHERE source_path=? AND kind='asset' LIMIT 1", (rel,)
            ).fetchone()
        if row is not None:
            out.append((str(row[0]), "confirmed", f"at {rel}:{line}"))
    for fr in g.frames:
        parts = fr.split(".")
        tail = ".".join(parts[-2:]) if len(parts) >= 2 else fr
        rows = conn.execute(
            "SELECT uri FROM nodes WHERE kind='symbol' AND (uri LIKE ? ESCAPE '\\' "
            "OR uri LIKE ? ESCAPE '\\') LIMIT 3",
            ("%::" + _esc(tail), "%." + _esc(tail)),
        ).fetchall()
        for r in rows:
            out.append((str(r[0]), "likely" if len(rows) == 1 else "guess", f"stack frame {fr}"))
    seen: set[str] = set()
    uniq: list[tuple[str, str, str]] = []
    for u, c, ev in out:
        if u not in seen:
            seen.add(u)
            uniq.append((u, c, ev))
    return uniq[:MAX_RELATED]


def _esc(s: str) -> str:
    return s.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def error_uri(engine: str, key: str) -> str:
    """URI of an error group."""
    return make_uri(engine, "error", key)


def build_delta(conn: sqlite3.Connection, engine: str, groups: list[ErrorGroup]) -> UnitDelta:
    """The ``@errors`` unit: one node per group plus links to the code it points at."""
    ud = UnitDelta()
    for g in groups:
        uri = error_uri(engine, g.key)
        attrs = {
            "error_kind": g.kind,
            "message": g.message,
            "sample": g.sample,
            "stack": g.stack,
            "count": g.count,
            "first": g.first,
            "last": g.last,
            "file": g.file,
            "line": g.line,
        }
        ud.nodes.append(
            NodeSpec(
                "error",
                uri,
                (g.sample or g.message)[:120],
                0,
                0,
                sha256_text(json.dumps(attrs, sort_keys=True)),
                attrs,
            )
        )
        for target, conf, ev in related(conn, g):
            ud.edges.append(EdgeSpec(uri, "REFS_ASSET", {"uri": target}, ev, confidence=conf))
    return ud
