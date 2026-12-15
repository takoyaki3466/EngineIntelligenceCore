"""Unified node URIs: ``{engine}://{domain}/{path}::{qualname}``."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Uri:
    """A parsed unified URI."""

    engine: str
    domain: str
    path: str
    qualname: str = ""

    def __str__(self) -> str:
        return make_uri(self.engine, self.domain, self.path, self.qualname)


def make_uri(engine: str, domain: str, path: str, qualname: str = "") -> str:
    """Build a URI. ``path`` always uses ``/`` separators."""
    path = path.replace("\\", "/").lstrip("/")
    base = f"{engine}://{domain}/{path}"
    return f"{base}::{qualname}" if qualname else base


def parse_uri(text: str) -> Uri | None:
    """Split a URI into its parts, or return None when ``text`` is not a URI."""
    engine, sep, rest = text.partition("://")
    if not sep or not engine or "/" not in rest:
        return None
    domain, _, tail = rest.partition("/")
    path, _, qualname = tail.partition("::")
    return Uri(engine, domain, path, qualname)
