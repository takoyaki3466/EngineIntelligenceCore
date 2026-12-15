"""``.eic/inbox/*.jsonl``: GraphDelta units written by editor plugins (all engines).

One line is one unit::

    {"unit": "Content/BP_Player.uasset", "content_hash": "...", "nodes": [...],
     "edges": [...], "props": [...], "deleted": false}

Field names follow ``NodeSpec``/``EdgeSpec``/``PropSpec``. The unit is stored under the
source path ``inbox:<unit>`` so it never collides with the adapter's own unit for the same
file; a node whose URI an adapter unit already owns is dropped (files win over exports).
Applied files move to ``inbox/done/``; after a full rebuild they are replayed from there.
``inbox/state.json`` records ``{unit: content_hash}`` so adapters can tell which binary
assets have export data.
"""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
from dataclasses import dataclass, field, fields
from pathlib import Path
from typing import Any

from eic.adapters.base import EdgeSpec, GraphDelta, NodeSpec, PropSpec, UnitDelta
from eic.config import eic_dir
from eic.logs import get_logger
from eic.store.db import ApplyStats, Store

PREFIX = "inbox:"
MAX_LINE = 32 * 1024 * 1024  # = inbox-serve MAX_BODY: a record it accepts is never skipped


def inbox_dir(root: Path) -> Path:
    return eic_dir(root) / "inbox"


def done_dir(root: Path) -> Path:
    return inbox_dir(root) / "done"


def pending_files(root: Path) -> list[Path]:
    """Unapplied inbox files, oldest name first (plugins name them by time)."""
    d = inbox_dir(root)
    return sorted(p for p in d.glob("*.jsonl") if p.is_file()) if d.is_dir() else []


def unit_key(unit: str) -> str:
    return PREFIX + unit


def load_state(root: Path) -> dict[str, str]:
    p = inbox_dir(root) / "state.json"
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return {str(k): str(v) for k, v in data.items()} if isinstance(data, dict) else {}


def known_units(root: Path) -> dict[str, str]:
    """``{unit: content_hash}`` from applied and pending inbox lines (pending wins)."""
    out = load_state(root)
    for p in pending_files(root):
        for rec in _records(p):
            if rec.deleted:
                out.pop(rec.unit, None)
            else:
                out[rec.unit] = rec.content_hash
    return out


@dataclass
class Record:
    """One parsed inbox line."""

    unit: str
    content_hash: str
    deleted: bool
    delta: UnitDelta = field(default_factory=UnitDelta)


def _build(cls: type[Any], obj: Any) -> Any:
    if not isinstance(obj, dict):
        raise ValueError(f"{cls.__name__} must be an object")
    names = {f.name for f in fields(cls)}
    return cls(**{k: v for k, v in obj.items() if k in names})


def parse_record(obj: Any) -> Record:
    """Validate one JSON object. Raises ValueError with the reason."""
    if not isinstance(obj, dict) or not isinstance(obj.get("unit"), str) or not obj["unit"]:
        raise ValueError("a line needs a non-empty string 'unit'")
    unit = obj["unit"].replace("\\", "/").lstrip("/")
    if ".." in unit.split("/"):
        raise ValueError(f"unit outside the project: {unit}")
    deleted = obj.get("deleted", False)
    if not isinstance(deleted, bool):
        raise ValueError("'deleted' must be true or false")
    rec = Record(unit, str(obj.get("content_hash", "")), deleted)
    try:
        rec.delta.nodes = [_build(NodeSpec, n) for n in obj.get("nodes", [])]
        rec.delta.edges = [_build(EdgeSpec, e) for e in obj.get("edges", [])]
        rec.delta.props = [_build(PropSpec, p) for p in obj.get("props", [])]
    except TypeError as e:  # a required field missing
        raise ValueError(str(e)) from e
    for n in rec.delta.nodes:
        if not isinstance(n.uri, str) or "://" not in n.uri:
            raise ValueError(f"node uri is not a URI: {n.uri!r}")
        if not isinstance(n.attrs, dict):
            raise ValueError("node attrs must be an object")
    for edge in rec.delta.edges:
        if not isinstance(edge.target, dict):
            raise ValueError("edge target must be an object")
    return rec


def _records(path: Path) -> list[Record]:
    out: list[Record] = []
    log = get_logger()
    try:
        with path.open(encoding="utf-8-sig", errors="replace") as fh:
            for no, line in enumerate(fh, 1):
                if not line.strip():
                    continue
                if len(line) > MAX_LINE:
                    log.warning("inbox %s:%d skipped: line over %d bytes", path.name, no, MAX_LINE)
                    continue
                try:
                    out.append(parse_record(json.loads(line)))
                except ValueError as e:
                    log.warning("inbox %s:%d skipped: %s", path.name, no, e)
    except OSError as e:
        log.warning("cannot read inbox %s: %s", path, e)
    return out


def _owned_elsewhere(conn: sqlite3.Connection, uris: list[str], key: str) -> set[str]:
    out: set[str] = set()
    for i in range(0, len(uris), 500):
        chunk = uris[i : i + 500]
        marks = ",".join("?" * len(chunk))
        for r in conn.execute(f"SELECT uri, source_path FROM nodes WHERE uri IN ({marks})", chunk):
            if r[1] != key:
                out.add(str(r[0]))
    return out


def _mark_asset(conn: sqlite3.Connection, unit: str, has_export: bool) -> None:
    """The adapter's asset node of ``unit`` stops (or starts) being ``unindexed``."""
    for r in conn.execute(
        "SELECT id, attrs_json FROM nodes WHERE source_path=? AND kind='asset'", (unit,)
    ).fetchall():
        a: dict[str, Any] = json.loads(r[1])
        if not a.get("binary"):
            continue
        a["inbox"] = has_export
        a.pop("unindexed", None)
        if not has_export:
            a["unindexed"] = True
        conn.execute(
            "UPDATE nodes SET attrs_json=? WHERE id=?",
            (json.dumps(a, sort_keys=True, ensure_ascii=False), r[0]),
        )


def _done_order(p: Path) -> tuple[str, int]:
    """``a.jsonl`` before ``a.1.jsonl`` (a collision renamed by ``finish`` came later)."""
    stem, _, n = p.stem.rpartition(".")
    return (stem, int(n)) if stem and n.isdigit() else (p.stem, 0)


@dataclass
class IngestResult:
    """What one ingest applied (``files`` move to done/ after the transaction commits)."""

    stats: ApplyStats = field(default_factory=ApplyStats)
    units: list[str] = field(default_factory=list)  # source paths touched (``inbox:…``)
    files: list[Path] = field(default_factory=list)
    state: dict[str, str] = field(default_factory=dict)


def ingest(store: Store, root: Path, engine: str, replay: bool = False) -> IngestResult:
    """Apply pending files (and, when ``replay``, everything in done/ first) inside the
    caller's transaction. Call ``finish`` after the commit."""
    res = IngestResult(state={} if replay else load_state(root))
    sources: list[Path] = []
    if replay and done_dir(root).is_dir():
        sources += sorted(done_dir(root).glob("*.jsonl"), key=_done_order)
    pending = pending_files(root)
    sources += pending
    res.files = pending
    touched: set[str] = set()
    for path in sources:
        for rec in _records(path):
            key = unit_key(rec.unit)
            touched.add(key)
            if rec.deleted:
                res.state.pop(rec.unit, None)
                st = store.apply_delta(GraphDelta(removed=[key]), engine)
                _mark_asset(store.conn, rec.unit, False)
            else:
                taken = _owned_elsewhere(store.conn, [n.uri for n in rec.delta.nodes], key)
                if taken:
                    get_logger().warning(
                        "inbox %s: %d node(s) already owned by project files, skipped",
                        rec.unit,
                        len(taken),
                    )
                    rec.delta.nodes = [n for n in rec.delta.nodes if n.uri not in taken]
                res.state[rec.unit] = rec.content_hash
                st = store.apply_delta(GraphDelta(units={key: rec.delta}), engine)
                _mark_asset(store.conn, rec.unit, True)
            for f in fields(ApplyStats):
                setattr(res.stats, f.name, getattr(res.stats, f.name) + getattr(st, f.name))
            res.units.append(rec.unit)
    res.units = sorted(touched | set(res.units))
    return res


def finish(root: Path, res: IngestResult) -> None:
    """After the commit: save the state and move applied files to done/."""
    if not res.files and not res.units:
        return
    d = done_dir(root)
    d.mkdir(parents=True, exist_ok=True)
    tmp = inbox_dir(root) / "state.json.tmp"
    tmp.write_text(json.dumps(res.state, sort_keys=True, indent=1), encoding="utf-8")
    os.replace(tmp, inbox_dir(root) / "state.json")
    for p in res.files:
        target = d / p.name
        n = 1
        while target.exists():
            target = d / f"{p.stem}.{n}{p.suffix}"
            n += 1
        try:
            shutil.move(str(p), str(target))
        except OSError as e:  # re-applying the same lines later is harmless
            get_logger().warning("cannot move %s to done/: %s", p.name, e)


def write_lines(root: Path, lines: list[dict[str, Any]], name: str) -> Path:
    """Write records atomically as a new inbox file (used by ``inbox-serve``)."""
    d = inbox_dir(root)
    d.mkdir(parents=True, exist_ok=True)
    final = d / f"{name}.jsonl"
    tmp = d / f".{name}.tmp"
    with tmp.open("w", encoding="utf-8", newline="\n") as fh:
        for obj in lines:
            fh.write(json.dumps(obj, ensure_ascii=False) + "\n")
    os.replace(tmp, final)
    return final
