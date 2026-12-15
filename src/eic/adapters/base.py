"""The ``EngineAdapter`` contract (requirements 4.1) and the data it exchanges."""

from __future__ import annotations

import hashlib
from abc import ABC, abstractmethod
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from eic.graph.resolve import Externals

# A file state is (mtime_ns, size, sha256-hex).
FileState = tuple[int, int, str]

KINDS = ("symbol", "scene_node", "component", "asset", "signal", "blueprint_node", "error")
RELS = (
    "CONTAINS",
    "ATTACHES",
    "CALLS",
    "IMPORTS",
    "BINDS_EVENT",
    "REFS_ASSET",
    "OVERRIDES",
    "INHERITS",
)
CONFIDENCES = ("confirmed", "likely", "guess", "dynamic_suspect", "unindexed", "unresolved")


def sha256_bytes(data: bytes) -> str:
    """Hex SHA-256 of ``data``."""
    return hashlib.sha256(data).hexdigest()


def sha256_text(text: str) -> str:
    """Hex SHA-256 of UTF-8 ``text``."""
    return sha256_bytes(text.encode("utf-8"))


@dataclass
class EngineInfo:
    """What ``detect`` found."""

    engine: str
    version: str
    root: Path
    details: dict[str, Any] = field(default_factory=dict)


@dataclass
class ChangeSet:
    """Units (extraction groups keyed by project-relative path) that changed."""

    added: list[str] = field(default_factory=list)
    modified: list[str] = field(default_factory=list)
    removed: list[str] = field(default_factory=list)
    state: dict[str, FileState] = field(default_factory=dict)
    full: bool = False

    @property
    def changed(self) -> list[str]:
        return sorted(self.added + self.modified)

    def is_empty(self) -> bool:
        return not (self.added or self.modified or self.removed)


@dataclass
class NodeSpec:
    """A node as produced by an adapter."""

    kind: str
    uri: str
    name: str
    line_start: int = 0
    line_end: int = 0
    content_hash: str = ""
    attrs: dict[str, Any] = field(default_factory=dict)


@dataclass
class EdgeSpec:
    """An edge from ``src_uri``. ``target`` says how to find the destination.

    target forms: ``{"uri": u}``, ``{"guid": g}``, ``{"script_guid": g}``,
    ``{"type": name}``, ``{"method": name, "on_type": t, "caller": cls}``,
    ``{"dynamic": name, "api": api}``, ``{"event_method": name, "script_guid": g}``.
    """

    src_uri: str
    rel: str
    target: dict[str, Any]
    evidence: str = ""
    confidence: str = ""
    attrs: dict[str, Any] = field(default_factory=dict)

    def key(self) -> tuple[str, str, str, str]:
        import json

        return (
            self.src_uri,
            self.rel,
            json.dumps(self.target, sort_keys=True),
            self.evidence,
        )


@dataclass
class PropSpec:
    """A property that differs from its default."""

    node_uri: str
    key: str
    value: str
    is_override: bool = False
    origin_uri: str = ""


@dataclass
class UnitDelta:
    """Everything extracted from one unit (a file plus its sidecars)."""

    nodes: list[NodeSpec] = field(default_factory=list)
    edges: list[EdgeSpec] = field(default_factory=list)
    props: list[PropSpec] = field(default_factory=list)


@dataclass
class GraphDelta:
    """Units to replace and units to drop."""

    units: dict[str, UnitDelta] = field(default_factory=dict)
    removed: list[str] = field(default_factory=list)


@dataclass
class SourceExcerpt:
    """An L3 excerpt of a source file."""

    path: str
    line_start: int
    line_end: int
    text: str


@dataclass
class NormalizedError:
    """One compile or runtime error occurrence as an adapter read it (P3)."""

    kind: str
    message: str
    stack: str = ""
    uri: str = ""
    count: int = 1
    time: str = ""
    file: str = ""
    line: int = 0


class NotImplementedPhase(NotImplementedError):
    """Raised by contract methods planned for a later phase."""


class EngineAdapter(ABC):
    """Read contract (P0-P5) plus the P6 write contract as stubs."""

    engine: str = ""

    def __init__(self, root: Path) -> None:
        self.root = root

    @classmethod
    @abstractmethod
    def detect(cls, project_root: Path) -> EngineInfo | None:
        """Return EngineInfo when ``project_root`` belongs to this engine."""

    @abstractmethod
    def scan_changes(self, since_state: dict[str, FileState], full: bool = False) -> ChangeSet:
        """Compare the files on disk against ``since_state`` (``full`` marks every unit)."""

    @abstractmethod
    def extract(self, change_set: ChangeSet) -> GraphDelta:
        """Extract nodes, edges and props for the changed units."""

    def read_l3(self, node_uri: str, range_hint: tuple[int, int] | None) -> SourceExcerpt:
        """Return the source lines of ``node_uri``'s file (``range_hint`` is 1-based, inclusive)."""
        from eic.uri import parse_uri

        parsed = parse_uri(node_uri)
        rel = parsed.path if parsed else node_uri
        return read_file_range(self.root, rel, range_hint)

    def externals(self) -> Externals:
        """Names this engine defines outside the project (used by the resolver)."""
        return Externals()

    def error_sources(self) -> list[Path]:
        """Files whose change means new errors (default: ``.eic/errors.jsonl``)."""
        d = self.root / ".eic"
        return [d / "errors.jsonl", d / "errors.jsonl.1"]

    def current_error_count(self) -> int:
        """Occurrences in the current error log only (rotated history excluded)."""
        from eic.errors import read_errors_jsonl

        return sum(e.count for e in read_errors_jsonl(self.root / ".eic" / "errors.jsonl"))

    def collect_errors(self) -> list[NormalizedError]:
        """Read errors from ``.eic/errors.jsonl`` (one JSON object per line)."""
        from eic.errors import read_errors_jsonl

        return read_errors_jsonl(self.root / ".eic" / "errors.jsonl")

    def plan_patch(self, patch_spec: dict[str, Any]) -> Any:
        """P6."""
        raise NotImplementedPhase("plan_patch is planned for P6")

    def apply_patch(self, patch_plan: Any) -> Any:
        """P6."""
        raise NotImplementedPhase("apply_patch is planned for P6")

    def verify_patch(self, patch_result: Any) -> Any:
        """P6."""
        raise NotImplementedPhase("verify_patch is planned for P6")


class OutsideRootError(ValueError):
    """A path points outside the project root."""


def safe_path(root: Path, rel: str) -> Path:
    """Resolve ``rel`` under ``root`` and refuse anything outside it."""
    root_r = root.resolve()
    p = (root_r / rel).resolve()
    if not p.is_relative_to(root_r):
        raise OutsideRootError(f"path is outside the project root: {rel}")
    return p


def read_text(path: Path) -> tuple[str, bool]:
    """Read UTF-8 text (BOM skipped). Returns (text, ok); undecodable bytes are replaced."""
    data = path.read_bytes()
    try:
        return data.decode("utf-8-sig"), True
    except UnicodeDecodeError:
        return data.decode("utf-8-sig", errors="replace"), False


def read_file_range(root: Path, rel: str, rng: tuple[int, int] | None) -> SourceExcerpt:
    """Read lines ``rng`` (1-based, inclusive) of ``root/rel``."""
    p = safe_path(root, rel)
    if not p.is_file():
        raise FileNotFoundError(rel)
    lines = read_text(p)[0].splitlines()
    start, end = rng if rng else (1, len(lines))
    start = max(1, start)
    end = min(len(lines), end if end > 0 else len(lines))
    text = "\n".join(lines[start - 1 : end]) if end >= start else ""
    return SourceExcerpt(rel.replace("\\", "/"), start, end, text)


def stat_scan(root: Path, files: list[str], since: dict[str, FileState]) -> dict[str, FileState]:
    """Return current states for ``files``; hashes are reused when mtime and size match."""
    out: dict[str, FileState] = {}
    for rel in files:
        st = (root / rel).stat()
        old = since.get(rel)
        if old and old[0] == st.st_mtime_ns and old[1] == st.st_size:
            out[rel] = old
        else:
            out[rel] = (st.st_mtime_ns, st.st_size, sha256_bytes((root / rel).read_bytes()))
    return out


def group_changes(
    unit_files: dict[str, list[str]],
    since: dict[str, FileState],
    now: dict[str, FileState],
    full: bool,
    unit_fn: Callable[[str], str] | None = None,
) -> ChangeSet:
    """Build a ChangeSet from per-unit file lists and old/new file states. ``unit_fn`` maps
    a previously seen file to its unit (default: ``X.meta`` belongs to ``X``)."""
    cs = ChangeSet(state=now, full=full)
    old_units: dict[str, list[str]] = {}
    for rel in since:
        old_units.setdefault((unit_fn or unit_of)(rel), []).append(rel)
    for unit, files in sorted(unit_files.items()):
        old_files = old_units.get(unit)
        if full or not old_files:
            (cs.modified if old_files else cs.added).append(unit)
            continue
        if sorted(old_files) != sorted(files) or any(since[f][2] != now[f][2] for f in files):
            cs.modified.append(unit)
    cs.removed = sorted(u for u in old_units if u not in unit_files)
    return cs


def unit_of(rel: str) -> str:
    """The unit a file belongs to: ``X.meta`` belongs to ``X``."""
    return rel[:-5] if rel.endswith(".meta") else rel
