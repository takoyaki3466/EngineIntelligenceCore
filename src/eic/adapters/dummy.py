"""A tiny line-based adapter used to test the store and the update pipeline (P0).

A project is a dummy project when it has a ``.eic_dummy`` file. Each ``*.dummy`` file is a
unit with lines ``node <name> [kind]``, ``edge <src> <REL> <dst>`` (``dst`` may be
``<file>::<name>``) and ``prop <name> <key>=<value>``.
"""

from __future__ import annotations

from pathlib import Path

from eic.adapters.base import (
    ChangeSet,
    EdgeSpec,
    EngineAdapter,
    EngineInfo,
    FileState,
    GraphDelta,
    NodeSpec,
    PropSpec,
    UnitDelta,
    group_changes,
    read_text,
    sha256_text,
    stat_scan,
)
from eic.uri import make_uri


class DummyAdapter(EngineAdapter):
    """Adapter for ``.dummy`` test projects."""

    engine = "dummy"

    @classmethod
    def detect(cls, project_root: Path) -> EngineInfo | None:
        if (project_root / ".eic_dummy").is_file():
            return EngineInfo("dummy", "1", project_root)
        return None

    def _files(self) -> list[str]:
        return sorted(
            p.relative_to(self.root).as_posix()
            for p in self.root.rglob("*.dummy")
            if ".eic" not in p.relative_to(self.root).parts
        )

    def scan_changes(self, since_state: dict[str, FileState], full: bool = False) -> ChangeSet:
        files = self._files()
        now = stat_scan(self.root, files, since_state)
        return group_changes({f: [f] for f in files}, since_state, now, full)

    def extract(self, change_set: ChangeSet) -> GraphDelta:
        delta = GraphDelta(removed=list(change_set.removed))
        for unit in change_set.changed:
            delta.units[unit] = self._extract_unit(unit)
        return delta

    def _uri(self, unit: str, name: str) -> str:
        if "::" in name:
            path, _, qual = name.partition("::")
            return make_uri("dummy", "node", path, qual)
        return make_uri("dummy", "node", unit, name)

    def _extract_unit(self, unit: str) -> UnitDelta:
        text, _ = read_text(self.root / unit)
        ud = UnitDelta()
        node_lines: dict[str, list[str]] = {}
        nodes: dict[str, NodeSpec] = {}
        for lineno, raw in enumerate(text.splitlines(), 1):
            parts = raw.split()
            if not parts:
                continue
            if parts[0] == "node" and len(parts) >= 2:
                kind = parts[2] if len(parts) > 2 else "symbol"
                nodes[parts[1]] = NodeSpec(
                    kind, self._uri(unit, parts[1]), parts[1], lineno, lineno
                )
                node_lines.setdefault(parts[1], []).append(raw)
            elif parts[0] == "edge" and len(parts) == 4:
                ud.edges.append(
                    EdgeSpec(
                        self._uri(unit, parts[1]),
                        parts[2],
                        {"uri": self._uri(unit, parts[3])},
                        evidence=f"{unit}:{lineno}",
                    )
                )
            elif parts[0] == "prop" and len(parts) == 3 and "=" in parts[2]:
                key, _, value = parts[2].partition("=")
                ud.props.append(PropSpec(self._uri(unit, parts[1]), key, value))
                node_lines.setdefault(parts[1], []).append(raw)
        for name, n in nodes.items():
            n.content_hash = sha256_text("\n".join(node_lines.get(name, [])))
            ud.nodes.append(n)
        return ud
