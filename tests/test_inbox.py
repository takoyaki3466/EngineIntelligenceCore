"""Inbox ingestion (plugin exports as GraphDelta JSONL) and the localhost endpoint."""

from __future__ import annotations

import json
import shutil
import threading
import urllib.error
import urllib.request
from collections.abc import Iterator
from pathlib import Path

import pytest
from conftest import FIXTURES, edges_from

from eic import inbox, inbox_server
from eic.indexer import index_path, init_project, make_adapter, run_update
from eic.logs import close_logging
from eic.store.db import Store

LAVA = "roblox://place/game::Workspace/Lava"
COMBAT_INST = "roblox://place/game::ServerScriptService/Server/Combat"


def record(deleted: bool = False) -> dict[str, object]:
    return {
        "unit": "studio/Workspace.rbxm",
        "content_hash": "h1",
        "deleted": deleted,
        "nodes": [
            {"kind": "scene_node", "uri": LAVA, "name": "Lava", "attrs": {"class_name": "Part"}},
            # owned by a project file: the file wins, this one is dropped
            {"kind": "scene_node", "uri": COMBAT_INST, "name": "Combat", "attrs": {}},
        ],
        "edges": [
            {
                "src_uri": LAVA,
                "rel": "BINDS_EVENT",
                "target": {"uri": "roblox://place/game::ReplicatedStorage/Remotes/DamageEvent"},
                "evidence": "Touched -> DamageEvent (studio)",
                "confidence": "likely",
            }
        ],
        "props": [{"node_uri": LAVA, "key": "attr:Damage", "value": "50"}],
    }


@pytest.fixture
def rbx(tmp_path: Path) -> Iterator[Path]:
    dst = tmp_path / "roblox_min"
    shutil.copytree(FIXTURES / "roblox_min", dst)
    init_project(dst, engine="roblox")
    yield dst
    close_logging()


def _update(root: Path, full: bool = False) -> Store:
    store = Store(index_path(root))
    run_update(store, make_adapter(store, root), full=full)
    return store


def _node(store: Store, uri: str) -> tuple[str, str] | None:
    row = store.conn.execute("SELECT source_path, name FROM nodes WHERE uri=?", (uri,)).fetchone()
    return None if row is None else (row[0], row[1])


def test_parse_record_validation() -> None:
    rec = inbox.parse_record(record())
    assert rec.unit == "studio/Workspace.rbxm" and len(rec.delta.nodes) == 2
    for bad in (
        {},
        {"unit": "../x"},
        {"unit": "a", "nodes": [{"kind": "x"}]},
        {"unit": "a", "nodes": [{"kind": "x", "uri": "nope", "name": "n"}]},
        {"unit": "a", "edges": [{"src_uri": "a://b/c", "rel": "CALLS", "target": "x"}]},
    ):
        with pytest.raises(ValueError):
            inbox.parse_record(bad)


def test_ingest_replay_and_delete(rbx: Path) -> None:
    inbox.write_lines(rbx, [record(), {"unit": "x", "nodes": "broken"}], "001")
    store = _update(rbx)
    try:
        assert _node(store, LAVA) == ("inbox:studio/Workspace.rbxm", "Lava")
        assert _node(store, COMBAT_INST) == ("src/server/Combat.server.luau", "Combat")
        dmg = "roblox://place/game::ReplicatedStorage/Remotes/DamageEvent"
        assert edges_from(store, LAVA, "BINDS_EVENT") == [(dmg, "likely")]
        assert not inbox.pending_files(rbx)
        assert (rbx / ".eic/inbox/done/001.jsonl").is_file()
        assert inbox.load_state(rbx) == {"studio/Workspace.rbxm": "h1"}
        fts = store.conn.execute(
            "SELECT COUNT(*) FROM nodes_fts WHERE nodes_fts MATCH 'Lava'"
        ).fetchone()[0]
        assert fts == 1
    finally:
        store.close()
    store = _update(rbx, full=True)  # a rebuild replays done/
    try:
        assert _node(store, LAVA) is not None
    finally:
        store.close()
    inbox.write_lines(rbx, [record(deleted=True)], "002")
    store = _update(rbx)
    try:
        assert _node(store, LAVA) is None and _node(store, COMBAT_INST) is not None
        assert inbox.load_state(rbx) == {}
    finally:
        store.close()


@pytest.fixture
def server(rbx: Path) -> Iterator[str]:
    srv = inbox_server.make_server(rbx, 0)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    yield f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown()
    srv.server_close()


def _post(url: str, body: bytes, headers: dict[str, str] | None = None) -> tuple[int, dict]:
    req = urllib.request.Request(url, body, {"Content-Type": "application/json", **(headers or {})})
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read())


def test_server(server: str, rbx: Path) -> None:
    code, body = _post(f"{server}/delta", json.dumps([record()]).encode())
    assert code == 200 and body["accepted"] == 1
    assert len(inbox.pending_files(rbx)) == 1
    code, body = _post(f"{server}/delta", b'{"unit": "../etc"}')
    assert code == 400 and "outside" in body["error"]
    code, _ = _post(f"{server}/delta", b"[]", {"Origin": "https://example.com"})
    assert code == 403
    line = {"kind": "runtime", "message": "ServerScriptService.Server.Combat:9: boom"}
    code, body = _post(f"{server}/errors", json.dumps(line).encode())
    assert code == 200 and body["accepted"] == 1
    store = _update(rbx)
    try:
        assert _node(store, LAVA) is not None
        row = store.conn.execute("SELECT attrs_json FROM nodes WHERE kind='error'").fetchone()
        assert json.loads(row[0])["file"] == "src/server/Combat.server.luau"
    finally:
        store.close()


def test_deleted_must_be_bool_and_done_order(tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        inbox.parse_record({"unit": "a", "deleted": "false"})
    names = ["b.jsonl", "a.1.jsonl", "a.jsonl", "a.2.jsonl"]
    ordered = sorted((tmp_path / n for n in names), key=inbox._done_order)
    assert [p.name for p in ordered] == ["a.jsonl", "a.1.jsonl", "a.2.jsonl", "b.jsonl"]


def test_server_refuses_foreign_host_and_missing_length(server: str) -> None:
    code, _ = _post(f"{server}/delta", b"[]", {"Host": "evil.example:7781"})
    assert code == 403
    req = urllib.request.Request(f"{server}/health", headers={"Host": "rebind.example"})
    with pytest.raises(urllib.error.HTTPError) as e:
        urllib.request.urlopen(req, timeout=10)
    assert e.value.code == 403
