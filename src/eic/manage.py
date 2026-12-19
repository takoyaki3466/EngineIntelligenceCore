"""Housekeeping behind the agent skills: AGENTS.md entry, remap, reset and self-update."""

from __future__ import annotations

import copy
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tomllib
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from eic.config import DEFAULT_CONFIG, EIC_DIR, eic_dir, load_config
from eic.indexer import (
    EXIT_ARGS,
    EXIT_NO_INDEX,
    EXIT_NOT_FOUND,
    EXIT_NOT_IMPL,
    EXIT_REJECTED,
    EicError,
    choose_engine,
    init_project,
)
from eic.logs import close_logging

REPO_URL = "https://github.com/takoyaki3466/EngineIntelligenceCore"
PACKAGE_NAME = "engine-intelligence-core"
AGENTS_FILE = "AGENTS.md"
MARK = "<!-- eic -->"
AGENTS_LINE = (
    "- `.eic/` : Engine Intelligence Core index of this game project. Before reading scenes "
    "or code, ask `eic status`, `eic query <text>`, `eic scene-map`, `eic inspect <target>`, "
    "`eic wiring <target>`, `eic impact <target>|--git` and `eic read <target>` "
    f"(`--json` for machine output) {MARK}"
)
# Removed by remap (relative to .eic/). config.json, bench.jsonl and pending inbox/*.jsonl stay.
REMAP_TARGETS = (
    "index.db",
    "index.db-wal",
    "index.db-shm",
    "cache",
    "logs",
    "inbox/done",
    "backups",
)


# --- project root -------------------------------------------------------------------------
def find_eic_root(start: Path) -> Path | None:
    """Walk up from ``start`` to the first folder that has a ``.eic/`` folder."""
    cur = start.resolve()
    for d in (cur, *cur.parents):
        if (d / EIC_DIR).is_dir():
            return d
    return None


def eic_root(given: str | None) -> Path:
    """``--root`` (which must hold ``.eic/``) or the nearest folder with ``.eic/``."""
    if given:
        root = Path(given).resolve()
        if not eic_dir(root).is_dir():
            raise EicError(EXIT_NO_INDEX, f"no {EIC_DIR}/ under {root}")
        return root
    found = find_eic_root(Path.cwd())
    if found is None:
        raise EicError(EXIT_NO_INDEX, f"no {EIC_DIR}/ here or above (nothing to do)")
    return found


# --- AGENTS.md ----------------------------------------------------------------------------
def _read_text(path: Path) -> tuple[str, str]:
    """(text with ``\\n`` newlines, the file's newline; prefixed with ``bom:`` for a BOM)."""
    data = path.read_bytes()
    bom = data.startswith(b"\xef\xbb\xbf")
    raw = data.decode("utf-8-sig")
    nl = "\r\n" if "\r\n" in raw else "\n"
    return raw.replace("\r\n", "\n"), ("bom:" if bom else "") + nl


def _write_text(path: Path, text: str, nl: str) -> None:
    bom = nl.startswith("bom:")
    data = text.replace("\n", nl.removeprefix("bom:")).encode("utf-8")
    path.write_bytes((b"\xef\xbb\xbf" if bom else b"") + data)


def agents_md_add(folder: Path) -> str:
    """Add (or refresh) the EIC line in ``folder/AGENTS.md``; returns created|added|updated|
    unchanged. The line goes at the end of the ``## Directory Map`` section when there is one."""
    path = folder / AGENTS_FILE
    if not path.exists():
        path.write_text(f"# AGENTS\n\n## Directory Map\n{AGENTS_LINE}\n", encoding="utf-8")
        return "created"
    text, nl = _read_text(path)
    lines = text.split("\n")
    marked = [i for i, line in enumerate(lines) if MARK in line]
    if marked:
        if all(lines[i] == AGENTS_LINE for i in marked) and len(marked) == 1:
            return "unchanged"
        lines[marked[0]] = AGENTS_LINE
        lines = [line for i, line in enumerate(lines) if i not in marked[1:]]
        _write_text(path, "\n".join(lines), nl)
        return "updated"
    heading = next(
        (i for i, line in enumerate(lines) if line.strip().lower() == "## directory map"), None
    )
    if heading is None:
        body = text.rstrip("\n")
        _write_text(path, (body + "\n\n" if body else "") + AGENTS_LINE + "\n", nl)
        return "added"
    end = next((i for i in range(heading + 1, len(lines)) if lines[i].startswith("#")), len(lines))
    at = end
    while at > heading + 1 and not lines[at - 1].strip():
        at -= 1
    lines.insert(at, AGENTS_LINE)
    _write_text(path, "\n".join(lines), nl)
    return "added"


def agents_md_lines(folder: Path) -> list[str]:
    """The EIC lines (with the marker) in ``folder/AGENTS.md``."""
    path = folder / AGENTS_FILE
    if not path.is_file():
        return []
    return [line for line in _read_text(path)[0].split("\n") if MARK in line]


def agents_md_remove(folder: Path) -> int:
    """Remove the EIC lines from ``folder/AGENTS.md``; returns how many were removed."""
    path = folder / AGENTS_FILE
    if not path.is_file():
        return 0
    text, nl = _read_text(path)
    lines = text.split("\n")
    kept = [line for line in lines if MARK not in line]
    if len(kept) == len(lines):
        return 0
    out = "\n".join(kept)
    if text.endswith("\n"):  # drop the blank line agents_md_add put before an appended line
        out = out.rstrip("\n") + "\n"
    _write_text(path, out, nl)
    return len(lines) - len(kept)


# --- remap / reset ------------------------------------------------------------------------
def _rmtree(path: Path) -> None:
    def onexc(func: Callable[..., object], p: str, _exc: BaseException) -> None:
        os.chmod(p, stat.S_IWRITE)  # read-only files on Windows
        func(p)

    if path.is_dir() and not path.is_symlink():
        shutil.rmtree(path, onexc=onexc)
    else:
        path.unlink(missing_ok=True)


@dataclass
class Plan:
    """What remap or reset would remove (paths relative to the project root)."""

    remove: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


def remap_plan(root: Path) -> Plan:
    plan = Plan()
    d = eic_dir(root)
    for rel in REMAP_TARGETS:
        if (d / rel).exists():
            plan.remove.append(f"{EIC_DIR}/{rel}")
    cfg = load_config(root)
    if cfg.get("weights") != DEFAULT_CONFIG["weights"]:
        plan.notes.append(f"{EIC_DIR}/config.json: weights -> defaults")
    engine = cfg.get("engine") or "(detect)"
    plan.notes.append(f"rebuild with engine {engine}; config.json otherwise kept")
    return plan


def remap(root: Path, no_embed: bool = False) -> tuple[Plan, str]:
    """Delete the index, logs, caches, replayed inbox and backups, reset learned weights and
    rebuild with the engine saved in config.json. Returns (plan, engine)."""
    plan = remap_plan(root)
    cfg = load_config(root)  # raises ConfigError before anything is deleted
    engine = str(cfg.get("engine") or "") or None
    choose_engine(root, engine)  # an unusable engine stops here, before deleting
    close_logging()  # release .eic/logs/eic.log
    d = eic_dir(root)
    for rel in REMAP_TARGETS:
        _rmtree(d / rel)
    path = d / "config.json"
    if path.is_file():
        data = json.loads(path.read_text(encoding="utf-8-sig"))
        data["weights"] = copy.deepcopy(DEFAULT_CONFIG["weights"])
        path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    info, _ = init_project(root, engine, no_embed)
    return plan, info.engine


def reset_plan(root: Path) -> Plan:
    plan = Plan()
    if eic_dir(root).exists():
        plan.remove.append(f"{EIC_DIR}/")
    n = len(agents_md_lines(root))
    if n:
        plan.remove.append(f"{AGENTS_FILE}: {n} EIC line(s)")
    return plan


def reset(root: Path) -> Plan:
    """Delete ``.eic/`` and the EIC line of AGENTS.md. Project files are not touched."""
    plan = reset_plan(root)
    close_logging()
    _rmtree(eic_dir(root))
    agents_md_remove(root)
    return plan


# --- self-update --------------------------------------------------------------------------
def parse_version(text: str) -> tuple[int, ...]:
    """``"0.1.10"`` -> ``(0, 1, 10)``; anything after the numbers is ignored."""
    m = re.match(r"\s*v?(\d+(?:\.\d+)*)", text)
    if not m:
        raise EicError(EXIT_ARGS, f"not a version: {text!r}")
    return tuple(int(x) for x in m.group(1).split("."))


def pyproject_version(text: str) -> str:
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError as e:
        raise EicError(EXIT_ARGS, f"pyproject.toml is not valid TOML: {e}") from e
    version = data.get("project", {}).get("version")
    if not isinstance(version, str):
        raise EicError(EXIT_ARGS, "pyproject.toml has no [project] version")
    return version


def source_repo() -> Path:
    """The source checkout this ``eic`` runs from (an editable install)."""
    repo = Path(__file__).resolve().parents[2]
    pp = repo / "pyproject.toml"
    if not pp.is_file() or PACKAGE_NAME not in pp.read_text(encoding="utf-8-sig"):
        raise EicError(
            EXIT_NOT_IMPL,
            f"eic is not installed from a source folder ({repo}); install it with "
            f"`git clone {REPO_URL}` and `pip install -e .`",
        )
    return repo


def _git(repo: Path, *args: str) -> str:
    try:
        cp = subprocess.run(
            ["git", *args], cwd=repo, capture_output=True, text=True, encoding="utf-8"
        )
    except FileNotFoundError as e:
        raise EicError(EXIT_NOT_IMPL, "git is not installed") from e
    if cp.returncode != 0:
        raise EicError(EXIT_REJECTED, f"git {' '.join(args)} failed: {cp.stderr.strip()}")
    return cp.stdout


def pip_install(repo: Path) -> None:
    cp = subprocess.run([sys.executable, "-m", "pip", "install", "-q", "-e", str(repo)])
    if cp.returncode != 0:
        raise EicError(EXIT_REJECTED, f"pip install -e {repo} failed (exit {cp.returncode})")


@dataclass
class UpdateResult:
    repo: Path
    local: str
    remote: str
    upstream: str
    action: str  # up-to-date | available | updated


def self_update(
    repo: Path,
    check_only: bool = False,
    install: Callable[[Path], None] = pip_install,
) -> UpdateResult:
    """Compare the ``[project] version`` of the checkout with its upstream branch and, when
    the upstream is newer, fast-forward and reinstall."""
    if not (repo / ".git").exists():
        raise EicError(
            EXIT_NOT_IMPL,
            f"{repo} is not a git clone; get the latest version from {REPO_URL} "
            "(git clone, then pip install -e .)",
        )
    local = pyproject_version((repo / "pyproject.toml").read_text(encoding="utf-8-sig"))
    try:
        upstream = _git(repo, "rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{u}").strip()
    except EicError as e:
        raise EicError(EXIT_NOT_FOUND, "the current branch has no upstream branch") from e
    remote_name = upstream.split("/", 1)[0]
    _git(repo, "fetch", "--quiet", remote_name)
    remote = pyproject_version(_git(repo, "show", f"{upstream}:pyproject.toml"))
    result = UpdateResult(repo, local, remote, upstream, "up-to-date")
    if parse_version(remote) <= parse_version(local):
        return result
    result.action = "available"
    if check_only:
        return result
    if _git(repo, "status", "--porcelain", "--untracked-files=no").strip():
        raise EicError(
            EXIT_REJECTED,
            f"{repo} has uncommitted changes; commit or stash them, then run again",
        )
    _git(repo, "pull", "--ff-only", "--quiet")
    install(repo)
    result.local = pyproject_version((repo / "pyproject.toml").read_text(encoding="utf-8-sig"))
    result.action = "updated"
    return result
