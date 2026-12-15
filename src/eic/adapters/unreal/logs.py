"""Errors from ``Saved/Logs/<Project>.log`` (the current session) and its
``*-backup-*.log`` predecessors: Blueprint compile errors, ``Error:`` lines, script
"Accessed None" warnings, ensures, and MSVC/clang compile errors in build output.
"""

from __future__ import annotations

import re
from pathlib import Path

from eic.adapters.base import NormalizedError, read_text

_PREFIX = re.compile(r"^\[[^\]]*\]\[\s*\d+\]")  # [2026.01.01-10.00.00:000][  0]
_CATEGORY = re.compile(r"^(Log\w+):\s*(Error|Warning|Fatal|Display)?:?\s*(.*)$")
_MSVC = re.compile(
    r"^(?P<file>.+?)\((?P<line>\d+)(?:,\d+)?\)\s*:\s*(?:fatal )?error\s+\w*:?\s*(?P<msg>.*)$"
)
_CLANG = re.compile(r"^(?P<file>.+?):(?P<line>\d+):(?:\d+:)?\s*(?:fatal )?error:\s*(?P<msg>.*)$")
_GAME_PATH = re.compile(r"(/Game/[\w/]+)")
_RUNTIME_WARN = ("Accessed None", "Infinite loop", "Script Stack", "Attempted to access")
MAX_LINES = 200_000


def log_files(root: Path) -> tuple[Path | None, list[Path]]:
    """(current log, older backups newest first)."""
    d = root / "Saved" / "Logs"
    if not d.is_dir():
        return None, []
    logs = [p for p in d.glob("*.log") if p.is_file()]
    backups = sorted((p for p in logs if "-backup-" in p.name), key=lambda p: p.name, reverse=True)
    current = [p for p in logs if "-backup-" not in p.name]
    current.sort(key=lambda p: p.stat().st_mtime_ns, reverse=True)
    return (current[0] if current else None), backups


def _rel(root: Path, raw: str) -> str:
    p = raw.strip().replace("\\", "/")
    root_s = root.resolve().as_posix().rstrip("/") + "/"
    if p.lower().startswith(root_s.lower()):
        return p[len(root_s) :]
    for anchor in ("Source/", "Plugins/"):
        i = p.find("/" + anchor)
        if i >= 0:
            return p[i + 1 :]
        if p.startswith(anchor):
            return p
    return ""


def parse_log(root: Path, text: str) -> list[NormalizedError]:
    out: list[NormalizedError] = []
    stack_for: NormalizedError | None = None
    for n, raw in enumerate(text.splitlines()):
        if n >= MAX_LINES:
            break
        line = _PREFIX.sub("", raw).strip()
        if not line:
            continue
        m = _MSVC.match(line) or _CLANG.match(line)
        if m:
            out.append(
                NormalizedError(
                    "compile",
                    m.group("msg"),
                    file=_rel(root, m.group("file")),
                    line=int(m.group("line")),
                )  # fmt: skip
            )
            stack_for = None
            continue
        c = _CATEGORY.match(line)
        if not c:
            if stack_for is not None and raw[:1] in ("\t", " "):  # an indented stack frame
                stack_for.stack = (stack_for.stack + "\n" + line).strip()
            continue
        cat, level, msg = c.group(1), c.group(2) or "", c.group(3)
        if stack_for is not None and cat == "LogScript" and level != "Error":
            if msg.startswith("Script call stack"):
                continue
            if msg.strip() and not msg.startswith("Script Msg"):
                stack_for.stack = (stack_for.stack + "\n" + msg.strip()).strip()
                continue
        stack_for = None
        if level in ("Error", "Fatal"):
            kind = "compile" if cat in ("LogBlueprint", "LogCompile") else "runtime"
            if "Ensure condition failed" in msg:
                kind = "assert"
            e = NormalizedError(kind, f"{cat}: {msg}")
            out.append(e)
            stack_for = e
        elif level == "Warning" and any(w in msg for w in _RUNTIME_WARN):
            e = NormalizedError("runtime", f"{cat}: {msg}")
            out.append(e)
            stack_for = e
    return out


def _asset_location(root: Path, e: NormalizedError) -> None:
    """Point an error without a file at the first project asset its text names."""
    for m in _GAME_PATH.finditer(e.message + "\n" + e.stack):
        base = "Content/" + m.group(1)[len("/Game/") :].rstrip("/")
        for ext in (".uasset", ".umap"):
            if (root / (base + ext)).is_file():
                e.file = base + ext
                return


def read_unreal_errors(root: Path, current_only: bool = False) -> list[NormalizedError]:
    current, backups = log_files(root)
    files = ([] if current_only else backups[:1][::-1]) + ([current] if current else [])
    out: list[NormalizedError] = []
    for p in files:
        try:
            out += parse_log(root, read_text(p)[0])
        except OSError:
            continue
    for e in out:
        if not e.file:
            _asset_location(root, e)
    return out
