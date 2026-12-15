"""Unity errors: ``.eic/errors.jsonl`` written by ``plugins/unity/Editor/EicErrorExporter.cs``.

Each line: ``{"time", "kind": "compile|Error|Exception|Assert|Warning", "message", "stack",
"file", "line"}`` (plus the rotated ``errors.jsonl.1``). Plain ``Log`` entries are ignored.
"""

from __future__ import annotations

from pathlib import Path

from eic.adapters.base import NormalizedError
from eic.errors import read_errors_jsonl

IGNORED_KINDS = {"log"}


def read_unity_errors(root: Path, current_only: bool = False) -> list[NormalizedError]:
    """Errors exported by the Unity Editor script (``current_only``: since the last
    compile / play-mode start, when the script moves the log to ``errors.jsonl.1``)."""
    d = root / ".eic"
    occ = [] if current_only else read_errors_jsonl(d / "errors.jsonl.1")
    occ += read_errors_jsonl(d / "errors.jsonl")
    return [e for e in occ if e.kind.lower() not in IGNORED_KINDS]
