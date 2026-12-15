"""A/B/C benchmark (requirements 11): grep baseline, structure index, adaptive full.

Token counts are an approximation from characters: 4 ASCII characters = 1 token,
1 non-ASCII character = 1 token.
"""

from __future__ import annotations

import copy
import json
import os
import re
import sqlite3
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from eic.adapters.base import EngineAdapter
from eic.config import DEFAULT_CONFIG, weights_for
from eic.search import context, embed, fts
from eic.search.router import route
from eic.search.score import QueryResult, run_query
from eic.store.db import Store

CONFIGS = ("A", "B", "C")
GREP_FILES = 10
TEXT_EXTS = {
    ".cs", ".unity", ".prefab", ".asset", ".lua", ".luau", ".json", ".rbxlx",
    ".h", ".hpp", ".cpp", ".uproject", ".ini", ".log", ".txt", ".md",
}  # fmt: skip
SKIP_DIRS = {".eic", ".git", "Library", "Temp", "Logs", "obj", "Binaries", "Intermediate"}
TOKEN_NOTE = "tokens are approximate: 4 ASCII chars = 1, 1 non-ASCII char = 1"


def approx_tokens(text: str) -> int:
    """Character-based token estimate."""
    ascii_n = sum(1 for c in text if ord(c) < 128)
    return (ascii_n + 3) // 4 + (len(text) - ascii_n)


@dataclass
class Task:
    """One evaluation task."""

    id: str
    text: str
    expected: list[str]
    category: str = "search"
    intent: str | None = None


def load_suite(path: Path) -> list[Task]:
    """Read a JSONL suite: ``{"id", "text", "intent"?, "expected": [uri...], "category"}``."""
    tasks: list[Task] = []
    seen: set[str] = set()
    for n, raw in enumerate(path.read_text(encoding="utf-8-sig").splitlines(), 1):
        if not raw.strip():
            continue
        try:
            d = json.loads(raw)
            tasks.append(
                Task(
                    str(d["id"]),
                    str(d["text"]),
                    [str(u) for u in d["expected"]],
                    str(d.get("category", "search")),
                    d.get("intent"),
                )
            )
        except (ValueError, KeyError, TypeError) as e:
            raise ValueError(f"{path}:{n}: bad task ({e})") from e
        if tasks[-1].id in seen:
            raise ValueError(f"{path}:{n}: duplicate task id {tasks[-1].id!r}")
        seen.add(tasks[-1].id)
    return tasks


@dataclass
class TaskResult:
    """One task under one configuration."""

    id: str
    category: str
    success: bool
    tokens: int
    searches: int
    retries: int
    latency_ms: float


@dataclass
class ConfigResult:
    """All tasks under one configuration."""

    name: str
    status: str = "ok"
    index_s: float = 0.0
    tasks: list[TaskResult] = field(default_factory=list)

    def row(self) -> dict[str, Any]:
        n = len(self.tasks)
        if self.status != "ok" or not n:
            return {"config": self.name, "status": self.status}
        return {
            "config": self.name,
            "status": self.status,
            "tasks": n,
            "success_rate": round(sum(t.success for t in self.tasks) / n, 3),
            "tokens_total": sum(t.tokens for t in self.tasks),
            "tokens_avg": round(sum(t.tokens for t in self.tasks) / n, 1),
            "searches_avg": round(sum(t.searches for t in self.tasks) / n, 2),
            "retries": sum(t.retries for t in self.tasks),
            "latency_ms_avg": round(sum(t.latency_ms for t in self.tasks) / n, 2),
            "index_s": round(self.index_s, 3),
        }

    def by_category(self) -> dict[str, float]:
        cats: dict[str, list[bool]] = {}
        for t in self.tasks:
            cats.setdefault(t.category, []).append(t.success)
        return {c: round(sum(v) / len(v), 3) for c, v in sorted(cats.items())}


def expected_files(conn: sqlite3.Connection, task: Task) -> set[str]:
    """Source paths of the expected URIs."""
    out: set[str] = set()
    for u in task.expected:
        r = conn.execute("SELECT source_path FROM nodes WHERE uri=?", (u,)).fetchone()
        if r is not None:
            out.add(str(r[0]))
    return out


def expected_ids(conn: sqlite3.Connection, task: Task) -> set[int]:
    """Node ids of the expected URIs."""
    out: set[int] = set()
    for u in task.expected:
        r = conn.execute("SELECT id FROM nodes WHERE uri=?", (u,)).fetchone()
        if r is not None:
            out.add(int(r[0]))
    return out


# --- A: grep + read whole files ---------------------------------------------------------
def project_files(root: Path) -> list[Path]:
    """Text files a grep-based agent would search."""
    out: list[Path] = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS and not d.startswith(".")]
        for f in filenames:
            if Path(f).suffix.lower() in TEXT_EXTS:
                out.append(Path(dirpath) / f)
    return sorted(out)


def run_a(root: Path, conn: sqlite3.Connection, task: Task, files: list[Path]) -> TaskResult:
    """Grep each term, then read the (up to GREP_FILES) best files in full."""
    t0 = time.perf_counter()
    terms = [t for t in fts.query_terms(task.text) if len(t) >= 2] or [task.text]
    rx = [re.compile(re.escape(t), re.I) for t in terms]
    hits: list[tuple[int, str, str]] = []
    listing = 0
    for p in files:
        try:
            text = p.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        n = sum(len(r.findall(text)) for r in rx)
        if n:
            rel = p.relative_to(root).as_posix()
            hits.append((n, rel, text))
            listing += approx_tokens(rel) + 2
    hits.sort(key=lambda h: (-h[0], h[1]))
    read = hits[:GREP_FILES]
    tokens = listing + sum(approx_tokens(t) for _, _, t in read)
    ok = bool(expected_files(conn, task) & {rel for _, rel, _ in read})
    ms = (time.perf_counter() - t0) * 1000
    return TaskResult(task.id, task.category, ok, tokens, len(terms), 0, round(ms, 2))


# --- B / C: eic query -------------------------------------------------------------------
def _attempt(
    conn: sqlite3.Connection, res: QueryResult, level: str, limit: int, want: set[int]
) -> tuple[bool, int]:
    rep, ids = context.build_report(conn, res, level, limit)
    return bool(want & set(ids)), approx_tokens(rep.to_text())


def run_eic(
    root: Path,
    conn: sqlite3.Connection,
    cfg: dict[str, Any],
    task: Task,
    backend: embed.Backend | None,
    limit: int,
    weights: dict[str, dict[str, float]] | None = None,
) -> TaskResult:
    """L1 at ``limit``; when the expected node is missing, one retry at L2 with 2x limit."""
    t0 = time.perf_counter()
    want = expected_ids(conn, task)
    w = None if weights is None else weights[route(task.text, task.intent).intent]
    res = run_query(conn, root, cfg, task.text, task.intent, backend, w)
    ok, tokens = _attempt(conn, res, "L1", limit, want)
    retries = 0
    if not ok:
        retries = 1
        ok, more = _attempt(conn, res, "L2", limit * 2, want)
        tokens += more
    ms = (time.perf_counter() - t0) * 1000
    return TaskResult(task.id, task.category, ok, tokens, 1 + retries, retries, round(ms, 2))


def default_weights() -> dict[str, dict[str, float]]:
    """Fixed-rule weights (configuration B)."""
    cfg = {"weights": copy.deepcopy(DEFAULT_CONFIG["weights"])}
    return {i: weights_for(cfg, i) for i in DEFAULT_CONFIG["weights"]}


def config_weights(cfg: dict[str, Any]) -> dict[str, dict[str, float]]:
    """Weights from config.json (learned ones after ``eic tune --apply``)."""
    return {i: weights_for(cfg, i) for i in DEFAULT_CONFIG["weights"]}


def run_bench(
    store: Store,
    adapter: EngineAdapter,
    cfg: dict[str, Any],
    tasks: list[Task],
    configs: tuple[str, ...] = CONFIGS,
    limit: int = 5,
) -> list[ConfigResult]:
    """Run the chosen configurations over ``tasks``. B and C use a temporary copy of the
    index (rebuilt to time indexing), so the project's index and vectors are not touched."""
    with tempfile.TemporaryDirectory(prefix="eic-bench-") as tmp:
        copy_path = Path(tmp) / "index.db"
        dst = sqlite3.connect(str(copy_path))
        try:
            store.conn.backup(dst)
        finally:
            dst.close()
        work = Store(copy_path)
        try:
            return _run(work, adapter, cfg, tasks, configs, limit)
        finally:
            work.close()


def _run(
    store: Store,
    adapter: EngineAdapter,
    cfg: dict[str, Any],
    tasks: list[Task],
    configs: tuple[str, ...],
    limit: int,
) -> list[ConfigResult]:
    from eic.indexer import run_update

    root = adapter.root
    out: list[ConfigResult] = []
    b_index = 0.0
    if "B" in configs or "C" in configs:
        t0 = time.perf_counter()
        run_update(store, adapter, full=True, no_embed=True)
        b_index = time.perf_counter() - t0
    for name in configs:
        cr = ConfigResult(name)
        if name == "A":
            files = project_files(root)
            cr.tasks = [run_a(root, store.conn, t, files) for t in tasks]
        elif name == "B":
            cr.index_s = b_index
            w = default_weights()
            cr.tasks = [run_eic(root, store.conn, cfg, t, None, limit, w) for t in tasks]
        elif name == "C":
            c_cfg = copy.deepcopy(cfg)
            c_cfg.setdefault("embedding", {})["enabled"] = True
            try:
                backend = embed.make_backend(c_cfg)
            except embed.EmbedUnavailable:
                backend = None
            t0 = time.perf_counter()
            status = "unavailable"
            if backend is not None:
                with store.conn:
                    status = embed.refresh_vectors(store.conn, backend).status
            if status != "on":
                cr.status = "skipped (embedding unavailable)"
                out.append(cr)
                continue
            cr.index_s = b_index + time.perf_counter() - t0
            w = config_weights(cfg)
            cr.tasks = [run_eic(root, store.conn, c_cfg, t, backend, limit, w) for t in tasks]
        else:
            raise ValueError(f"unknown configuration {name!r} (A, B or C)")
        out.append(cr)
    return out
