"""What an adapter returns for a patch: new file texts, computed without writing anything."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass, field

from eic.patch.spec import PatchSpec


class PatchUnsupported(Exception):
    """The engine or the operation cannot be patched (exit code 5)."""


class PatchInvalid(ValueError):
    """The patch does not fit the project (unknown key, ambiguous target …; exit code 2)."""


@dataclass
class PlanRequest:
    spec: PatchSpec
    conn: sqlite3.Connection


@dataclass
class FileEdit:
    rel: str
    old: str | None  # None: the file is created
    new: str


@dataclass
class PatchPlan:
    """Edits plus the file whose hash locks the patch (the one that defines the target)."""

    lock_file: str
    edits: list[FileEdit] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    def edit_for(self, rel: str) -> FileEdit | None:
        return next((e for e in self.edits if e.rel == rel), None)
