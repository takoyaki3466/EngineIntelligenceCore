"""``eic`` command line: argparse, common options and exit codes.

Exit codes: 0 ok, 1 internal error, 2 bad arguments, 3 no index, 4 target not found,
5 command not implemented yet, 6 rejected (patch refused or rolled back, or tuned weights
failed the regression gate), 7 E-EMBED (embeddings enabled but the backend failed; see
``eic embed status``, or pass ``--no-embed``).
"""

from __future__ import annotations

import argparse
import contextlib
import json
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from eic import __version__, manage
from eic.adapters import registry
from eic.adapters.base import OutsideRootError
from eic.config import ConfigError, load_config
from eic.graph import query as q
from eic.indexer import (
    EXIT_ARGS,
    EXIT_EMBED,
    EXIT_INTERNAL,
    EXIT_NO_INDEX,
    EXIT_NOT_FOUND,
    EXIT_NOT_IMPL,
    EXIT_REJECTED,
    EicError,
    embed_error,
    ensure_fresh,
    find_root,
    init_project,
    make_adapter,
    open_store,
    run_update,
)
from eic.learn import bench, feedback, tune
from eic.logs import close_logging, get_logger, setup_logging
from eic.output import Finding, Report, truncate
from eic.search import context, embed, llama, score
from eic.store.db import Store, now_iso

NOT_IMPLEMENTED: dict[str, str] = {}


def _common(sub: bool) -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(add_help=False)
    d = argparse.SUPPRESS if sub else None
    p.add_argument("--root", default=d, help="project root (default: search upward from cwd)")
    p.add_argument("--json", action="store_true", default=d or False, help="JSON output")
    p.add_argument("--limit", type=int, default=d, help="max findings (default 20)")
    p.add_argument(
        "--no-update",
        action="store_true",
        default=d or False,
        help="skip the freshness check before a query",
    )
    p.add_argument(
        "--no-embed",
        action="store_true",
        default=d or False,
        help="run this command without embeddings (no semantic search, no model server)",
    )
    p.add_argument("--session", default=d, help="session id for query logs")
    p.add_argument("-v", "--verbose", action="store_true", default=d or False)
    return p


def build_parser() -> argparse.ArgumentParser:
    """The full argument parser."""
    parser = argparse.ArgumentParser(
        prog="eic",
        parents=[_common(False)],
        description="Engine Intelligence Core: index a game project into a SQLite graph.",
    )
    parser.add_argument("--version", action="version", version=f"eic {__version__}")
    subs = parser.add_subparsers(dest="command", metavar="COMMAND")
    c = _common(True)

    p = subs.add_parser("init", parents=[c], help="choose the engine and build the index")
    p.add_argument("path", nargs="?", default=".", help="project root (default: .)")
    p.add_argument(
        "--engine",
        choices=registry.ENGINES,
        help="unity|roblox|unreal (default: ask; the detected engine is the suggestion)",
    )
    p = subs.add_parser("update", parents=[c], help="incremental update")
    p.add_argument("--full", action="store_true", help="rebuild everything")
    subs.add_parser("status", parents=[c], help="index freshness and counts")
    p = subs.add_parser("scene-map", parents=[c], help="scene hierarchy skeleton")
    p.add_argument("scene", nargs="?", help="scene path or name (default: all scenes)")
    p.add_argument("--depth", type=int, default=0, help="max hierarchy depth (0 = all)")
    p = subs.add_parser("inspect", parents=[c], help="node details, overrides, components")
    p.add_argument("target", help="URI, path, qualname or name")
    p = subs.add_parser("wiring", parents=[c], help="code <-> scene/UI/event wiring")
    p.add_argument("target", help="URI, path, qualname or name")
    p = subs.add_parser("impact", parents=[c], help="reverse dependencies of targets")
    p.add_argument("targets", nargs="*", help="URIs, paths, qualnames or names")
    p.add_argument("--git", action="store_true", help="use files changed since HEAD")
    p.add_argument("--depth", type=int, default=3, help="max dependency hops (0 = no limit)")
    p = subs.add_parser("read", parents=[c], help="L3 source excerpt")
    p.add_argument("target", help="URI or project-relative path")
    p.add_argument("--lines", help="A:B (1-based, inclusive)")

    p = subs.add_parser("query", parents=[c], help="adaptive search (exact/lexical/semantic/graph)")
    p.add_argument("text", nargs="*", help="identifier, URI, error text or natural language")
    p.add_argument("--intent", help="locate|inspect|debug|impact|search|prepare (default: guess)")
    p.add_argument("--level", default="L1", help="L0 overview | L1 structure | L2 details")
    p = subs.add_parser("errors", parents=[c], help="compile and runtime errors")
    p.add_argument("--dedup", action="store_true", help="one entry per error (count, first, last)")
    p = subs.add_parser("feedback", parents=[c], help="label a session's results")
    p.add_argument("--useful", nargs="*", default=[], help="URIs that helped")
    p.add_argument("--failed", action="store_true", help="the session did not solve the task")
    p.add_argument("--summary", action="store_true", help="show L3 promotion / retry / errors")
    p = subs.add_parser("bench", parents=[c], help="A/B/C benchmark over a task suite")
    p.add_argument("--suite", help="JSONL task suite (default: .eic/bench.jsonl)")
    p.add_argument("--config", default="A,B,C", help="configurations to run (default A,B,C)")
    p = subs.add_parser("tune", parents=[c], help="fit search weights offline")
    p.add_argument("--suite", help="JSONL task suite (default: .eic/bench.jsonl)")
    p.add_argument("--method", default="grid", help="grid | logreg | gbdt (default grid)")
    p.add_argument("--apply", action="store_true", help="write the weights if they pass")
    p = subs.add_parser(
        "inbox-serve", parents=[c], help="localhost HTTP endpoint for editor plugins"
    )
    p.add_argument("--port", type=int, default=7781, help="port on 127.0.0.1 (default 7781)")
    p = subs.add_parser("patch", parents=[c], help="structured patch (dry-run by default)")
    p.add_argument("patch", help="patch JSON file, or inline JSON starting with {")
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--dry-run", action="store_true", help="show the diff and impact (default)")
    mode.add_argument("--apply", action="store_true", help="write, verify, roll back on failure")
    p = subs.add_parser("agents-md", parents=[c], help="add the EIC line to a folder's AGENTS.md")
    p.add_argument("path", nargs="?", default=".", help="folder with AGENTS.md (default: .)")
    p.add_argument("--remove", action="store_true", help="remove the EIC line instead")
    p = subs.add_parser(
        "remap", parents=[c], help="drop the index, logs and learned weights, then rebuild"
    )
    p.add_argument("--yes", action="store_true", help="do it (default: only list what goes)")
    p = subs.add_parser("reset", parents=[c], help="delete .eic/ and the AGENTS.md line")
    p.add_argument("--yes", action="store_true", help="do it (default: only list what goes)")
    p = subs.add_parser("self-update", parents=[c], help="update EIC from its git upstream")
    p.add_argument("--check", action="store_true", help="only compare the versions")
    p = subs.add_parser("model", parents=[c], help="embedding model and llama-server files")
    p.add_argument("action", choices=["pull"], help="pull: download and verify (SHA256)")
    p.add_argument(
        "--variant",
        default="all",
        choices=["all", *llama.VARIANTS],
        help="llama-server build(s) to install (default: all for this platform)",
    )
    p.add_argument(
        "--from",
        dest="source",
        metavar="DIR",
        help="install from files already downloaded into DIR (same names; SHA256 checked)",
    )
    p = subs.add_parser(
        "setup",
        parents=[c],
        help="one step: download and verify, start llama-server, embed a test sentence",
    )
    p.add_argument(
        "--variant",
        default="all",
        choices=["all", *llama.VARIANTS],
        help="llama-server build(s) to install and try (default: all, Vulkan first)",
    )
    p.add_argument("--from", dest="source", metavar="DIR", help="as for `eic model pull`")
    p = subs.add_parser("embed", parents=[c], help="the llama-server embedding process")
    p.add_argument("action", choices=["status", "stop"], help="status | stop")
    return parser


def _opt(args: argparse.Namespace, name: str, default: Any = None) -> Any:
    value = getattr(args, name, None)
    return default if value is None else value


def _root(args: argparse.Namespace) -> Path:
    given = _opt(args, "root")
    if given:
        root = Path(given).resolve()
        if not (root / ".eic" / "index.db").is_file():
            raise EicError(EXIT_NO_INDEX, f"no index under {root} (run `eic init` first)")
        return root
    found = find_root(Path.cwd())
    if found is None:
        raise EicError(EXIT_NO_INDEX, "no .eic/index.db here or above (run `eic init` first)")
    return found


def _emit(text: str) -> None:
    sys.stdout.buffer.write((text + "\n").encode("utf-8"))
    sys.stdout.flush()


def _log_query(
    store: Store,
    args: argparse.Namespace,
    route: str,
    ids: list[int],
    opened: list[int],
    t0: float,
    intent: str = "",
    observed: dict[str, Any] | None = None,
) -> None:
    """One query_logs row (no query text or source), plus the automatic observations:
    retries, and L3 promotion of earlier results when ``read``/``patch`` opens them."""
    session = _opt(args, "session", "") or ""
    intent = intent or args.command
    ts = now_iso()
    with store.conn:
        retried = feedback.is_retry(store.conn, session, intent, ts)
        if opened and intent in ("read", "patch"):
            feedback.mark_opened(store.conn, session, opened)
        store.conn.execute(
            "INSERT INTO query_logs(session_id, intent, route_used, returned_ids_json, "
            "l3_opened_ids_json, retried, latency_ms, feedback_json, created_at) "
            "VALUES(?,?,?,?,?,?,?,?,?)",
            (
                session,
                intent,
                route,
                json.dumps(ids),
                json.dumps(opened),
                int(retried),
                round((time.perf_counter() - t0) * 1000, 2),
                json.dumps(observed or {}),
                ts,
            ),
        )


def _error_count(store: Store, root: Path) -> int:
    """Errors in the current error file only (not the rotated ``.1``): the P4 metric."""
    return make_adapter(store, root).current_error_count()


def _ids_for(store: Store, findings: list[Finding]) -> list[int]:
    out: list[int] = []
    for f in findings:
        r = store.conn.execute("SELECT id FROM nodes WHERE uri=?", (f.uri,)).fetchone()
        if r is not None:
            out.append(int(r[0]))
    return out


# --- commands ---------------------------------------------------------------------------
def cmd_init(args: argparse.Namespace) -> int:
    root = Path(_opt(args, "root") or args.path).resolve()
    setup_logging(None, _opt(args, "verbose", False))
    engine = args.engine or _ask_engine(root)
    no_embed = bool(_opt(args, "no_embed", False))
    if not no_embed and root.is_dir():
        _pull_if_missing(load_config(root))
    info, res = init_project(root, engine, no_embed)
    setup_logging(root, _opt(args, "verbose", False))
    get_logger().info("init %s engine=%s version=%s", root, info.engine, info.version)
    report = Report(f"init {root}", "scan+extract+resolve")
    report.summary = [
        f"engine: {info.engine} {info.version}",
        f"units: {len(res.changed_units)}",
        f"stats: {json.dumps(res.stats)}",
        f"embedding: {res.semantic} ({res.embedded} units embedded)",
        f"seconds: {res.seconds:.2f}",
    ]
    store = open_store(root)
    try:
        report.index = _index_info(store, "fresh")
    finally:
        store.close()
    report.next.append("eic status / eic scene-map / eic wiring <Class>")
    _emit(report.render(_opt(args, "json", False)))
    return 0


def _pull_if_missing(cfg: dict[str, Any]) -> None:
    """``eic init``: fetch llama-server and the model when the llamacpp backend lacks them."""
    e = cfg.get("embedding", {})
    if not e.get("enabled") or e.get("backend", "llamacpp") != "llamacpp" or llama.is_installed():
        return
    print("eic: downloading the embedding runtime and model (once)...", file=sys.stderr)
    try:
        llama.pull(str(e.get("variant", "auto")), lambda m: print(m, file=sys.stderr, flush=True))
    except llama.LlamaError as err:
        raise embed_error(str(err)) from err


def _ask_engine(root: Path) -> str | None:
    """Ask which engine to index when run in a terminal; None (= detected) otherwise."""
    if not sys.stdin.isatty():
        return None
    found = registry.detect(root) if root.is_dir() else None
    guess = found[1].engine if found else ""
    if guess and guess not in registry.ENGINES:
        return None  # test-only adapters are not offered
    choices = "/".join(registry.ENGINES)
    prompt = f"engine [{choices}]" + (f" (detected: {guess}, Enter to accept)" if guess else "")
    while True:
        try:
            answer = input(prompt + ": ").strip().lower()
        except EOFError:
            return guess or None
        if not answer and guess:
            return guess
        if answer in registry.ENGINES:
            return answer
        print(f"choose one of {choices}", file=sys.stderr)


def _index_info(store: Store, status: str) -> dict[str, Any]:
    c = store.counts()
    return {
        "status": status,
        "unresolved_refs": c["unresolved_refs"],
        "unindexed_files": c["unindexed_files"],
    }


def cmd_update(args: argparse.Namespace, root: Path, store: Store) -> int:
    res = run_update(
        store, make_adapter(store, root), full=args.full, no_embed=_opt(args, "no_embed", False)
    )
    report = Report("update --full" if args.full else "update", "scan+extract+resolve")
    report.summary = [
        f"changed_units: {len(res.changed_units)}",
        f"removed_units: {len(res.removed_units)}",
        f"stats: {json.dumps(res.stats)}",
        f"embedding: {res.semantic} ({res.embedded} units embedded)",
        f"seconds: {res.seconds:.2f}",
    ]
    report.findings = [Finding("changed", u, u) for u in res.changed_units[:50]]
    report.findings += [Finding("removed", u, u) for u in res.removed_units[:50]]
    report.index = _index_info(store, "fresh")
    _emit(report.render(_opt(args, "json", False)))
    return 0


def cmd_status(args: argparse.Namespace, root: Path, store: Store) -> int:
    adapter = make_adapter(store, root)
    from eic.indexer import check_fresh

    cs = check_fresh(store, adapter)
    c = store.counts()
    cfg = load_config(root)
    report = Report("status", "meta")
    report.summary = [
        f"root: {root}",
        f"engine: {store.get_meta('engine')} {store.get_meta('engine_version')}",
        f"last_update: {store.get_meta('last_update')}",
        f"nodes: {json.dumps(c['nodes'], sort_keys=True)}",
        f"edges: {json.dumps(c['edges'], sort_keys=True)}",
        f"props: {c['props']}",
        _embedding_line(store, cfg),
    ]
    if not cfg["embedding"].get("enabled"):
        report.next.append(
            "embeddings are disabled in .eic/config.json (semantic search is off); set "
            '"embedding": {"enabled": true} to use them'
        )
    if not cs.is_empty():
        report.next.append(
            f"{len(cs.added)} added, {len(cs.modified)} modified, {len(cs.removed)} removed "
            "units since last update (run `eic update`)"
        )
    report.index = _index_info(store, "fresh" if cs.is_empty() else "stale")
    _emit(report.render(_opt(args, "json", False)))
    return 0


def _query(
    args: argparse.Namespace,
    root: Path,
    store: Store,
    body: Callable[[Report], tuple[list[Finding], list[int]]],
    task: str,
    route: str,
) -> int:
    t0 = time.perf_counter()
    # structure commands do not use vectors: refresh the graph only (query/update embed)
    index = ensure_fresh(store, make_adapter(store, root), _opt(args, "no_update", False), True)
    report = Report(task, route)
    findings, opened = body(report)
    report.findings = truncate(findings, _limit(args, root), report)
    ids = _ids_for(store, report.findings)
    report.index = index
    _log_query(store, args, route, ids, opened, t0)
    _emit(report.render(_opt(args, "json", False)))
    return 0


def _limit(args: argparse.Namespace, root: Path) -> int:
    value = _opt(args, "limit", load_config(root).get("limit", 20))
    if not isinstance(value, int) or isinstance(value, bool) or value < 0:
        raise EicError(EXIT_ARGS, f"limit must be a non-negative integer (0 = all), got {value!r}")
    return int(value)


def _one(store: Store, target: str) -> list[Any]:
    rows = q.find_nodes(store.conn, target)
    if not rows:
        raise EicError(EXIT_NOT_FOUND, f"no node matches {target!r}")
    return rows


def cmd_scene_map(args: argparse.Namespace, root: Path, store: Store) -> int:
    def body(report: Report) -> tuple[list[Finding], list[int]]:
        try:
            return q.scene_map(store.conn, args.scene, args.depth), []
        except q.NotFound as e:
            raise EicError(EXIT_NOT_FOUND, str(e)) from e

    task = f"scene-map {args.scene or '(all scenes)'}" + (
        f" --depth {args.depth}" if args.depth else ""
    )
    return _query(args, root, store, body, task, "graph:CONTAINS")


def cmd_inspect(args: argparse.Namespace, root: Path, store: Store) -> int:
    def body(report: Report) -> tuple[list[Finding], list[int]]:
        rows = _one(store, args.target)
        if len(rows) > 1:
            report.next.append(
                f"{len(rows)} nodes match; showing the first. Others: "
                + ", ".join(r["uri"] for r in rows[1:6])
            )
        return q.inspect_node(store.conn, rows[0]), []

    return _query(args, root, store, body, f"inspect {args.target}", "exact+props+graph")


def cmd_wiring(args: argparse.Namespace, root: Path, store: Store) -> int:
    def body(report: Report) -> tuple[list[Finding], list[int]]:
        rows = _one(store, args.target)
        findings, hidden = q.wiring(store.conn, rows)
        if hidden:
            report.next.append(f"{hidden} calls into engine/runtime APIs hidden (external)")
        if len(rows) > 1:
            report.next.append(f"{len(rows)} nodes matched {args.target!r}")
        return findings, []

    return _query(args, root, store, body, f"wiring {args.target}", "exact+graph")


def _git_changed(root: Path) -> list[str]:
    try:
        top = subprocess.run(
            ["git", "-C", str(root), "rev-parse", "--show-toplevel"],
            capture_output=True,
            encoding="utf-8",
            check=True,
        ).stdout.strip()
        out = subprocess.run(
            [
                "git",
                "-C",
                str(root),
                "-c",
                "core.quotepath=off",
                "diff",
                "--name-only",
                "-z",
                "HEAD",
            ],
            capture_output=True,
            encoding="utf-8",
            check=True,
        ).stdout
    except (OSError, subprocess.CalledProcessError) as e:
        raise EicError(EXIT_NOT_FOUND, f"git diff failed under {root}: {e}") from e
    top_p = Path(top).resolve()
    paths: list[str] = []
    for line in out.split("\0"):
        if not line.strip():
            continue
        full = (top_p / line.strip()).resolve()
        if full.is_relative_to(root.resolve()):
            rel = full.relative_to(root.resolve()).as_posix()
            paths.append(rel[:-5] if rel.endswith(".meta") else rel)
    return sorted(set(paths))


def cmd_impact(args: argparse.Namespace, root: Path, store: Store) -> int:
    if not args.targets and not args.git:
        raise EicError(EXIT_ARGS, "impact needs targets or --git")

    def body(report: Report) -> tuple[list[Finding], list[int]]:
        targets = list(args.targets)
        if args.git:
            changed = _git_changed(root)
            if not changed:
                report.next.append("git diff HEAD shows no changed files under the root")
            targets += changed
        seeds: list[Any] = []
        missing: list[str] = []
        for t in targets:
            rows = q.find_nodes(store.conn, t)
            if rows and rows[0]["kind"] == "asset":
                rows = store.conn.execute(
                    "SELECT * FROM nodes WHERE source_path=?", (rows[0]["source_path"],)
                ).fetchall()
            if rows:
                seeds += rows
            else:
                missing.append(t)
        if missing:
            report.next.append("not in the index: " + ", ".join(missing[:10]))
        if not seeds and not args.git:
            raise EicError(EXIT_NOT_FOUND, "no node matches " + ", ".join(targets))
        return q.impact(store.conn, seeds, args.depth), []

    task = " ".join(["impact", *args.targets] + (["--git"] if args.git else []))
    return _query(args, root, store, body, task, "graph:reverse")


def _embedding_line(store: Store, cfg: dict[str, Any]) -> str:
    """``embedding:`` line of ``eic status`` (never starts the server)."""
    e = cfg["embedding"]
    if not e.get("enabled"):
        return "embedding: disabled"
    name = str(e.get("backend", "llamacpp"))
    try:
        backend = embed.make_backend(cfg)  # builds the client only; no server is started
    except embed.EmbedUnavailable as err:
        return f"embedding: enabled, but {err}"
    model = backend.model_id if backend is not None else ""
    total = store.conn.execute("SELECT COUNT(*) FROM search_units").fetchone()[0]
    missing = embed.pending(store.conn, model)
    line = f"embedding: enabled ({name}), vectors {total - missing}/{total}"
    if name == "llamacpp":
        st = llama.status()
        srv = st["server"]
        if not st["installed"] or not st["model"]:
            line += ", runtime missing (run `eic setup`)"
        elif srv:
            line += f", server {srv['variant']} {srv['url']} (stops in {srv['stops_in_s']}s)"
        else:
            line += ", server stopped (starts on demand)"
    return line


def cmd_query(args: argparse.Namespace, root: Path, store: Store) -> int:
    text = " ".join(args.text).strip()
    if not text:
        raise EicError(EXIT_ARGS, "query needs text")
    level = str(args.level or "L1").upper()
    if level not in context.LEVELS:
        raise EicError(EXIT_ARGS, f"--level must be L0, L1 or L2 (L3 is `eic read`), got {level}")
    t0 = time.perf_counter()
    no_embed = bool(_opt(args, "no_embed", False))
    index = ensure_fresh(store, make_adapter(store, root), _opt(args, "no_update", False), no_embed)
    cfg = load_config(root)
    try:
        backend = embed.make_backend(cfg, no_embed)
    except embed.EmbedUnavailable as e:
        raise embed_error(str(e)) from e
    try:
        res = score.run_query(store.conn, root, cfg, text, args.intent, backend)
    except ValueError as e:
        raise EicError(EXIT_ARGS, str(e)) from e
    if res.semantic == "unavailable":
        raise embed_error("the query could not be embedded (see .eic/logs)")
    report, ids = context.build_report(
        store.conn,
        res,
        level,
        _limit(args, root),
        store.get_meta("engine") or "",
        store.get_meta("engine_version") or "",
    )
    report.index = index
    obs = {"error_count": _error_count(store, root)} if res.route.intent == "debug" else None
    _log_query(store, args, report.route, ids, [], t0, res.route.intent, obs)
    _emit(report.render(_opt(args, "json", False)))
    return 0


def cmd_errors(args: argparse.Namespace, root: Path, store: Store) -> int:
    t0 = time.perf_counter()
    adapter = make_adapter(store, root)
    index = ensure_fresh(store, adapter, _opt(args, "no_update", False), True)
    report = Report("errors --dedup" if args.dedup else "errors", "errors:" + adapter.engine)
    if args.dedup:
        rows = store.conn.execute(
            "SELECT * FROM nodes WHERE kind='error' ORDER BY "
            "json_extract(attrs_json, '$.last') DESC, json_extract(attrs_json, '$.count') DESC"
        ).fetchall()
        for r in rows:
            a = q.attrs(r)
            related = [
                f"{q._edge_dst_text(store.conn, e)} ({e['confidence']}, {e['evidence']})"
                for e in q.out_edges(store.conn, int(r["id"]))
            ]
            extra = {"kind": str(a.get("error_kind", "error")), "count": str(a.get("count", 1))}
            if a.get("first"):
                extra["first"] = str(a["first"])
                extra["last"] = str(a.get("last", ""))
            if a.get("stack"):
                extra["stack"] = " | ".join(str(a["stack"]).splitlines()[:3])
            if related:
                extra["related"] = "; ".join(related)
            report.findings.append(
                Finding(
                    f"{a.get('error_kind', 'error')}: {r['name']}",
                    r["uri"],
                    f"{a['file']}:{a['line']}" if a.get("file") else "",
                    "confirmed" if related else "unresolved",
                    "no project node matches the location" if not related else "",
                    extra=extra,
                )
            )
        total = sum(int(q.attrs(r).get("count", 1)) for r in rows)
        report.summary = [f"{len(rows)} distinct errors, {total} occurrences"]
    else:
        from eic import errors as err

        occ = adapter.collect_errors()
        for e in reversed(occ):
            kind = err.KIND_ALIASES.get(e.kind.lower(), e.kind.lower())
            key = err.error_key(kind, e.message, e.stack)
            first = e.message.strip().splitlines()[0] if e.message.strip() else ""
            report.findings.append(
                Finding(
                    f"{kind}: {first[:200]}",
                    err.error_uri(adapter.engine, key),
                    f"{e.file}:{e.line}" if e.file else "",
                    extra={"time": e.time} if e.time else {},
                )
            )
        report.summary = [f"{len(occ)} occurrences (newest first; --dedup groups them)"]
    if not report.findings:
        report.next.append(
            "no errors recorded (Unity: add plugins/unity/Editor/EicErrorExporter.cs)"
            if adapter.engine == "unity"
            else "no errors recorded"
        )
    report.findings = truncate(report.findings, _limit(args, root), report)
    report.index = index
    _log_query(
        store,
        args,
        report.route,
        _ids_for(store, report.findings),
        [],
        t0,
        "errors",
        {"error_count": _error_count(store, root)},
    )
    _emit(report.render(_opt(args, "json", False)))
    return 0


def cmd_feedback(args: argparse.Namespace, root: Path, store: Store) -> int:
    session = _opt(args, "session", "") or ""
    if args.summary:
        report = Report("feedback --summary", "query_logs")
        stats = feedback.summary(store.conn, session)
        report.summary = [f"{k}: {v}" for k, v in stats.items()]
        _emit(report.render(_opt(args, "json", False)))
        return 0
    if not session:
        raise EicError(EXIT_ARGS, "feedback needs --session ID (or --summary)")
    if not args.useful and not args.failed:
        raise EicError(EXIT_ARGS, "feedback needs --useful URI... and/or --failed")
    with store.conn:
        fb = feedback.record(store.conn, session, list(args.useful), bool(args.failed))
    report = Report(f"feedback --session {session}", "query_logs")
    known = [u for u in args.useful if q.find_nodes(store.conn, u)]
    report.findings = [Finding("useful", u) for u in known]
    unknown = sorted(set(args.useful) - set(known))
    if unknown:
        report.next.append("not in the index (kept as given): " + ", ".join(unknown[:10]))
    report.summary = [f"failed: {fb['failed']}", f"useful: {len(args.useful)}"]
    _emit(report.render(_opt(args, "json", False)))
    return 0


def _suite(args: argparse.Namespace, root: Path) -> list[bench.Task]:
    path = Path(args.suite) if args.suite else root / ".eic" / "bench.jsonl"
    if not path.is_file():
        raise EicError(EXIT_NOT_FOUND, f"no task suite at {path} (use --suite)")
    try:
        tasks = bench.load_suite(path)
    except ValueError as e:
        raise EicError(EXIT_ARGS, str(e)) from e
    if not tasks:
        raise EicError(EXIT_ARGS, f"{path} has no tasks")
    return tasks


def _table(rows: list[dict[str, Any]]) -> list[str]:
    cols: list[str] = []
    for r in rows:
        cols += [k for k in r if k not in cols]
    widths = {c: max(len(c), *(len(str(r.get(c, ""))) for r in rows)) for c in cols}
    out = ["  ".join(c.ljust(widths[c]) for c in cols)]
    out += ["  ".join(str(r.get(c, "")).ljust(widths[c]) for c in cols) for r in rows]
    return out


def cmd_bench(args: argparse.Namespace, root: Path, store: Store) -> int:
    tasks = _suite(args, root)
    configs = tuple(c.strip().upper() for c in str(args.config).split(",") if c.strip())
    if not configs or any(c not in bench.CONFIGS for c in configs):
        raise EicError(EXIT_ARGS, f"--config must list A, B and/or C, got {args.config!r}")
    k = int(_opt(args, "limit", 5))
    results = bench.run_bench(
        store, make_adapter(store, root), load_config(root), tasks, configs, k
    )
    rows = [r.row() for r in results]
    if _opt(args, "json", False):
        data = {
            "task": "bench",
            "tasks": len(tasks),
            "top_k": k,
            "note": bench.TOKEN_NOTE,
            "results": rows,
            "by_category": {r.name: r.by_category() for r in results if r.tasks},
        }
        _emit(json.dumps(data, ensure_ascii=False, indent=2))
        return 0
    lines = [f"TASK: bench ({len(tasks)} tasks, top {k})", f"NOTE: {bench.TOKEN_NOTE}", ""]
    lines += _table(rows)
    for r in results:
        if r.tasks:
            cats = ", ".join(f"{c} {v:.0%}" for c, v in r.by_category().items())
            lines.append(f"{r.name} by category: {cats}")
    _emit("\n".join(lines))
    return 0


def cmd_tune(args: argparse.Namespace, root: Path, store: Store) -> int:
    tasks = _suite(args, root)
    ensure_fresh(store, make_adapter(store, root), _opt(args, "no_update", False), True)
    k = int(_opt(args, "limit", 5))
    cfg = load_config(root)
    try:
        backend = embed.make_backend(cfg, bool(_opt(args, "no_embed", False)))
    except embed.EmbedUnavailable:
        backend = None
    try:
        res = tune.tune(store.conn, root, cfg, tasks, str(args.method), k, backend)
    except tune.TuneError as e:
        raise EicError(EXIT_ARGS, str(e)) from e
    if args.apply and res.accepted and res.changed:
        tune.apply_weights(root, res.weights)
        res.applied = True
    data = {
        "task": f"tune --method {res.method}",
        "top_k": k,
        "base_success": res.base_success,
        "new_success": res.new_success,
        "regression": "pass" if res.accepted else "fail",
        "lost": res.lost,
        "gained": res.gained,
        "applied": res.applied,
        "changed": res.changed,
        "notes": res.notes,
        "weights": res.weights,
    }
    code = EXIT_REJECTED if args.apply and not res.accepted else 0
    if _opt(args, "json", False):
        _emit(json.dumps(data, ensure_ascii=False, indent=2))
        return code
    lines = [
        f"TASK: tune --method {res.method} ({len(tasks)} tasks, top {k})",
        f"success: {res.base_success:.3f} -> {res.new_success:.3f}",
        f"regression: {data['regression']}"
        + (f" (lost: {', '.join(res.lost)})" if res.lost else ""),
        "applied: "
        + (
            "yes (.eic/config.json weights)"
            if res.applied
            else "no (unchanged)"
            if args.apply and res.accepted
            else "no"
        ),
        *[f"note: {n}" for n in res.notes],
        "",
    ]
    lines += _table([{"intent": i, **w} for i, w in res.weights.items()])
    if not args.apply and res.accepted and res.changed:
        lines += ["", "NEXT:", "- eic tune --apply (write these weights)"]
    _emit("\n".join(lines))
    return code


def cmd_read(args: argparse.Namespace, root: Path, store: Store) -> int:
    t0 = time.perf_counter()
    ensure_fresh(store, make_adapter(store, root), _opt(args, "no_update", False), True)
    rows = q.find_nodes(store.conn, args.target)
    rng: tuple[int, int] | None = None
    if args.lines:
        try:
            a, _, b = args.lines.partition(":")
            rng = (int(a), int(b) if b else int(a))
            if rng[0] < 1 or rng[1] < rng[0]:
                raise ValueError(args.lines)
        except ValueError as e:
            raise EicError(EXIT_ARGS, f"--lines must be A:B, got {args.lines!r}") from e
    opened: list[int] = []
    if rows and rows[0]["kind"] == "error":  # read the location the error was reported at
        ea = q.attrs(rows[0])
        if not ea.get("file"):
            raise EicError(
                EXIT_NOT_FOUND,
                f"{args.target} has no source location (see `eic errors --dedup`)",
            )
        line = int(ea.get("line") or 1)
        rel = str(ea["file"])
        rng = rng or (max(1, line - 5), line + 5)
    elif rows:
        r = rows[0]
        rel = r["source_path"]
        opened = [int(r["id"])]
        if rng is None and r["line_start"]:
            rng = (int(r["line_start"]), int(r["line_end"]))
    else:
        rel = args.target.replace("\\", "/")
    try:
        ex = make_adapter(store, root).read_l3(
            f"{store.get_meta('engine')}://file/{rel}", rng or (1, 200)
        )
    except OutsideRootError as e:
        raise EicError(EXIT_ARGS, str(e)) from e
    except FileNotFoundError as e:
        raise EicError(EXIT_NOT_FOUND, f"no node or file matches {args.target!r}") from e
    _log_query(store, args, "l3", opened, opened, t0, "read")
    if _opt(args, "json", False):
        _emit(
            json.dumps(
                {
                    "task": f"read {args.target}",
                    "path": ex.path,
                    "line_start": ex.line_start,
                    "line_end": ex.line_end,
                    "text": ex.text,
                },
                ensure_ascii=False,
                indent=2,
            )
        )
    else:
        _emit(
            f"TASK: read {args.target}\nSOURCE: {ex.path}:{ex.line_start}-{ex.line_end}\n"
            f"----\n{ex.text}"
        )
    return 0


def cmd_patch(args: argparse.Namespace, root: Path, store: Store) -> int:
    from eic.patch import runner
    from eic.patch import spec as pspec
    from eic.patch.plan import PatchInvalid, PatchUnsupported

    t0 = time.perf_counter()
    try:
        spec = pspec.load(args.patch, root)
    except pspec.PatchSpecError as e:
        raise EicError(EXIT_ARGS, f"invalid patch: {e}") from e
    adapter = make_adapter(store, root)
    index = ensure_fresh(store, adapter, _opt(args, "no_update", False), True)

    def update(st: Store, ad: Any) -> None:
        run_update(st, ad, no_embed=True)

    try:
        res = runner.run_patch(store, adapter, spec, bool(args.apply), update)
    except LookupError as e:
        raise EicError(EXIT_NOT_FOUND, str(e)) from e
    except PatchUnsupported as e:
        raise EicError(EXIT_NOT_IMPL, str(e)) from e
    except PatchInvalid as e:
        raise EicError(EXIT_ARGS, f"patch does not fit the project: {e}") from e
    except runner.PatchRejected as e:
        raise EicError(EXIT_REJECTED, f"patch rejected: {e}") from e
    except OutsideRootError as e:
        raise EicError(EXIT_ARGS, f"patch touches a path outside the project: {e}") from e
    mode = "apply" if args.apply else "dry-run"
    report = Report(f"patch {spec.target_uri}", f"patch:{mode}")
    report.summary = [
        f"lock_file: {res.lock_file}",
        f"expected_hash: sha256:{res.current_hash}"
        + (" (before the patch)" if res.applied else ""),
        *res.notes,
    ]
    if res.applied:
        report.summary.append(f"applied; backup: {res.backup}")
        with contextlib.suppress(OSError, OutsideRootError):
            report.summary.append(f"now: sha256:{runner.file_hash(root, res.lock_file)}")
    else:
        report.next.append("apply with --apply (expected_hash above goes into the patch)")
    report.findings = [Finding("impact", u, "") for u in res.impact]
    report.index = _index_info(store, index["status"]) if res.applied else index
    if res.target_id is not None:  # an applied patch promotes the target (L3 observation)
        opened = [res.target_id] if res.applied else []
        _log_query(store, args, f"patch:{mode}", [res.target_id], opened, t0, "patch")
    if _opt(args, "json", False):
        d = report.to_dict()
        d["diff"] = res.diff
        d["applied"] = res.applied
        _emit(json.dumps(d, ensure_ascii=False, indent=1))
    else:
        _emit(report.to_text() + "\n\nDIFF:\n" + ("\n".join(res.diff) or "(no change)"))
    return 0


def cmd_inbox_serve(args: argparse.Namespace, root: Path, store: Store) -> int:
    from eic import inbox_server

    if not 0 < args.port < 65536:
        raise EicError(EXIT_ARGS, f"--port must be 1..65535, got {args.port}")
    try:
        server = inbox_server.make_server(root, args.port)
    except OSError as e:
        raise EicError(EXIT_ARGS, f"cannot listen on 127.0.0.1:{args.port}: {e}") from e
    print(
        f"eic inbox-serve: http://127.0.0.1:{args.port} -> {root / '.eic' / 'inbox'} "
        "(POST /delta, POST /errors; Ctrl+C to stop)",
        file=sys.stderr,
        flush=True,
    )
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


def cmd_agents_md(args: argparse.Namespace) -> int:
    folder = Path(_opt(args, "root") or args.path).resolve()
    if not folder.is_dir():
        raise EicError(EXIT_NOT_FOUND, f"not a folder: {folder}")
    report = Report(f"agents-md {folder}", "AGENTS.md")
    if args.remove:
        n = manage.agents_md_remove(folder)
        report.summary = [f"removed {n} EIC line(s) from {manage.AGENTS_FILE}"]
    else:
        report.summary = [f"{manage.AGENTS_FILE}: {manage.agents_md_add(folder)}"]
    _emit(report.render(_opt(args, "json", False)))
    return 0


def _plan_report(task: str, plan: manage.Plan, done: bool) -> Report:
    report = Report(task, "plan" if not done else "done")
    verb = "removed" if done else "would remove"
    report.summary = [f"{verb}: {p}" for p in plan.remove] or [f"{verb}: (nothing)"]
    report.summary += plan.notes
    if not done:
        report.next.append(f"eic {task.split()[0]} --yes")
    return report


def cmd_remap(args: argparse.Namespace) -> int:
    root = manage.eic_root(_opt(args, "root"))
    if not args.yes:
        report = _plan_report(f"remap {root}", manage.remap_plan(root), False)
        _emit(report.render(_opt(args, "json", False)))
        return 0
    no_embed = bool(_opt(args, "no_embed", False))
    if not no_embed:
        _pull_if_missing(load_config(root))
    plan, engine = manage.remap(root, no_embed)
    report = _plan_report(f"remap {root}", plan, True)
    report.summary.append(f"rebuilt: engine {engine}")
    setup_logging(root, _opt(args, "verbose", False))
    get_logger().info("remap %s engine=%s", root, engine)
    store = open_store(root)
    try:
        report.index = _index_info(store, "fresh")
    finally:
        store.close()
    _emit(report.render(_opt(args, "json", False)))
    return 0


def cmd_reset(args: argparse.Namespace) -> int:
    root = manage.eic_root(_opt(args, "root"))
    if not args.yes:
        report = _plan_report(f"reset {root}", manage.reset_plan(root), False)
    else:
        report = _plan_report(f"reset {root}", manage.reset(root), True)
    _emit(report.render(_opt(args, "json", False)))
    return 0


def cmd_self_update(args: argparse.Namespace) -> int:
    res = manage.self_update(manage.source_repo(), check_only=args.check)
    report = Report(f"self-update {res.repo}", f"git {res.upstream}")
    report.summary = [
        f"local: {res.local}",
        f"upstream: {res.remote}",
        f"result: {res.action}",
    ]
    if res.action == "available":
        report.next.append("eic self-update")
    _emit(report.render(_opt(args, "json", False)))
    return 0


def cmd_model(args: argparse.Namespace) -> int:
    try:
        paths = llama.pull(
            str(args.variant),
            lambda m: print(m, file=sys.stderr, flush=True),
            _source(args),
        )
    except llama.LlamaError as e:
        raise embed_error(str(e)) from e
    report = Report("model pull", "download+sha256")
    report.summary = [f"build: llama.cpp {llama.LLAMA_BUILD}", *[f"ok: {p}" for p in paths]]
    report.next.append("eic embed status")
    _emit(report.render(_opt(args, "json", False)))
    return 0


def _source(args: argparse.Namespace) -> Path | None:
    given = _opt(args, "source")
    return Path(given).expanduser().resolve() if given else None


def cmd_setup(args: argparse.Namespace) -> int:
    try:
        res = llama.setup(
            str(args.variant), _source(args), lambda m: print(m, file=sys.stderr, flush=True)
        )
    except llama.LlamaError as e:
        raise embed_error(str(e)) from e
    if _opt(args, "json", False):
        _emit(json.dumps(res, ensure_ascii=False, indent=2))
        return 0
    _emit(
        f"ok: embeddings work (llama.cpp {res['build']} {res['variant']} on {res['platform']}, "
        f"{res['model']}, dim {res['dim']}, {res['seconds']}s)\n"
        f"home: {res['home']}\n"
        f"server: {res['url']} (stops after {res['idle_minutes']:g} idle minutes)"
    )
    return 0


def cmd_embed(args: argparse.Namespace) -> int:
    if args.action == "stop":
        was = llama.stop()
        _emit("llama-server stopped" if was else "llama-server was not running")
        return 0
    st = llama.status()
    if _opt(args, "json", False):
        _emit(json.dumps(st, ensure_ascii=False, indent=2))
        return 0
    srv = st["server"]
    lines = [
        f"llama.cpp {st['build']} ({st['platform']}), home {st['home']}",
        f"installed: {', '.join(st['installed']) or 'none'} (available: "
        f"{', '.join(st['available']) or 'none'})",
        f"model: {st['model'] or 'missing'}",
        "server: "
        + (
            f"{srv['variant']} {srv['url']} pid {srv['pid']} "
            f"{'healthy' if srv['healthy'] else 'NOT answering'}, idle {srv['idle_s']}s, "
            f"stops in {srv['stops_in_s']}s"
            if srv
            else "stopped (starts on demand)"
        ),
    ]
    if not st["installed"] or not st["model"]:
        lines.append("NEXT: eic setup")
    _emit("\n".join(lines))
    return 0 if st["installed"] and st["model"] else EXIT_EMBED


MANAGE_COMMANDS: dict[str, Callable[[argparse.Namespace], int]] = {
    "model": cmd_model,
    "setup": cmd_setup,
    "embed": cmd_embed,
    "agents-md": cmd_agents_md,
    "remap": cmd_remap,
    "reset": cmd_reset,
    "self-update": cmd_self_update,
}


COMMANDS: dict[str, Callable[[argparse.Namespace, Path, Store], int]] = {
    "update": cmd_update,
    "status": cmd_status,
    "scene-map": cmd_scene_map,
    "inspect": cmd_inspect,
    "wiring": cmd_wiring,
    "impact": cmd_impact,
    "read": cmd_read,
    "query": cmd_query,
    "errors": cmd_errors,
    "feedback": cmd_feedback,
    "bench": cmd_bench,
    "tune": cmd_tune,
    "inbox-serve": cmd_inbox_serve,
    "patch": cmd_patch,
}


def run(argv: list[str] | None = None) -> int:
    """Parse ``argv`` and run a command; returns the exit code."""
    parser = build_parser()
    args = parser.parse_args(argv)
    if not args.command:
        parser.print_help()
        return EXIT_ARGS
    if args.command in NOT_IMPLEMENTED:
        print(
            f"eic: `{args.command}` is not implemented yet (planned for "
            f"{NOT_IMPLEMENTED[args.command]})",
            file=sys.stderr,
        )
        return EXIT_NOT_IMPL
    if args.command == "init":
        return cmd_init(args)
    if args.command in MANAGE_COMMANDS:
        setup_logging(None, _opt(args, "verbose", False))
        return MANAGE_COMMANDS[args.command](args)
    root = _root(args)
    setup_logging(root, _opt(args, "verbose", False))
    store = open_store(root)
    try:
        return COMMANDS[args.command](args, root, store)
    finally:
        store.close()


def main(argv: list[str] | None = None) -> int:
    """Entry point with exit-code mapping."""
    try:
        return run(argv)
    except EicError as e:
        print(f"eic: {e}", file=sys.stderr)
        return e.code
    except ConfigError as e:
        print(f"eic: config error: {e}", file=sys.stderr)
        return EXIT_ARGS
    except Exception as e:  # noqa: BLE001 - last-resort handler
        get_logger().exception("internal error")
        print(f"eic: internal error: {e}", file=sys.stderr)
        return EXIT_INTERNAL
    finally:
        close_logging()


__all__ = ["main", "run", "build_parser"]
