"""The standard text format (requirements 6.2) and its ``--json`` twin."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any


@dataclass
class Finding:
    """One item of FINDINGS."""

    name: str
    uri: str
    source: str = ""
    confidence: str = ""
    evidence: str = ""
    overrides: str = ""
    extra: dict[str, str] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {"name": self.name, "uri": self.uri}
        for key in ("source", "confidence", "evidence", "overrides"):
            value = getattr(self, key)
            if value:
                d[key] = value
        if self.extra:
            d.update(self.extra)
        return d


@dataclass
class Report:
    """A full command result."""

    task: str
    route: str
    findings: list[Finding] = field(default_factory=list)
    next: list[str] = field(default_factory=list)
    index: dict[str, Any] = field(default_factory=dict)
    summary: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {"task": self.task, "route": self.route}
        if self.summary:
            d["summary"] = self.summary
        d["findings"] = [f.to_dict() for f in self.findings]
        d["next"] = self.next
        d["index"] = self.index
        return d

    def to_text(self) -> str:
        lines = [f"TASK: {self.task}", f"ROUTE: {self.route}", ""]
        if self.summary:
            lines.append("SUMMARY:")
            lines += [f"- {s}" for s in self.summary]
            lines.append("")
        lines.append("FINDINGS:")
        if not self.findings:
            lines.append("- (none)")
        for f in self.findings:
            lines.append(f"- {f.name}: {f.uri}")
            for key in ("source", "confidence", "evidence", "overrides"):
                value = getattr(f, key)
                if value:
                    lines.append(f"  {key}: {value}")
            for key, value in f.extra.items():
                lines.append(f"  {key}: {value}")
        if self.next:
            lines += ["", "NEXT:"] + [f"- {n}" for n in self.next]
        if self.index:
            lines += ["", "INDEX:"] + [f"- {k}: {v}" for k, v in self.index.items()]
        return "\n".join(lines)

    def render(self, as_json: bool) -> str:
        if as_json:
            return json.dumps(self.to_dict(), ensure_ascii=False, indent=2)
        return self.to_text()


def truncate(findings: list[Finding], limit: int, report: Report) -> list[Finding]:
    """Keep the first ``limit`` findings and note the rest in NEXT."""
    if limit > 0 and len(findings) > limit:
        report.next.append(f"{len(findings) - limit} more not shown (use --limit N)")
        return findings[:limit]
    return findings
