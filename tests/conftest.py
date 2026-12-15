"""Shared fixtures."""

from __future__ import annotations

import shutil
from collections.abc import Iterator
from pathlib import Path

import pytest

from eic.indexer import index_path, init_project
from eic.logs import close_logging
from eic.store.db import Store

FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture
def unity_project(tmp_path: Path) -> Path:
    """A fresh copy of tests/fixtures/unity_min."""
    dst = tmp_path / "unity_min"
    shutil.copytree(FIXTURES / "unity_min", dst)
    return dst


@pytest.fixture
def unity_store(unity_project: Path) -> Iterator[Store]:
    """The fixture indexed, with an open store."""
    init_project(unity_project)
    store = Store(index_path(unity_project))
    yield store
    store.close()
    close_logging()


def node_id(store: Store, uri: str) -> int:
    row = store.conn.execute("SELECT id FROM nodes WHERE uri=?", (uri,)).fetchone()
    assert row is not None, uri
    return int(row[0])


def edges_from(store: Store, src_uri: str, rel: str) -> list[tuple[str | None, str]]:
    """(dst uri, confidence) for edges of ``rel`` leaving ``src_uri``."""
    rows = store.conn.execute(
        "SELECT d.uri, e.confidence FROM edges e JOIN nodes s ON s.id=e.src_id "
        "LEFT JOIN nodes d ON d.id=e.dst_id WHERE s.uri=? AND e.rel=? ORDER BY e.id",
        (src_uri, rel),
    ).fetchall()
    return [(r[0], r[1]) for r in rows]
