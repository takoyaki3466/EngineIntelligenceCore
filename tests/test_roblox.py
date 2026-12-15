"""Roblox (Rojo) adapter: instance map, Luau extraction, wiring, incremental units, errors."""

from __future__ import annotations

import json
import shutil
from collections.abc import Iterator
from pathlib import Path

import pytest
from conftest import FIXTURES, edges_from, node_id

from eic.adapters.roblox import rojo
from eic.adapters.roblox.adapter import RobloxAdapter, inst_uri
from eic.adapters.roblox.luau import parse_luau, syntax_ok
from eic.indexer import index_path, init_project, make_adapter, run_update
from eic.logs import close_logging
from eic.store.db import Store

COMBAT = "roblox://script/src/server/Combat.server.luau"
DAMAGE = inst_uri("ReplicatedStorage/Remotes/DamageEvent")


@pytest.fixture
def rbx(tmp_path: Path) -> Path:
    dst = tmp_path / "roblox_min"
    shutil.copytree(FIXTURES / "roblox_min", dst)
    return dst


@pytest.fixture
def rstore(rbx: Path) -> Iterator[Store]:
    init_project(rbx, engine="roblox")
    store = Store(index_path(rbx))
    yield store
    store.close()
    close_logging()


def test_detect_and_instance_map(rbx: Path) -> None:
    info = RobloxAdapter.detect(rbx)
    assert info is not None and info.engine == "roblox" and info.version == "rojo"
    rp = rojo.load(rbx, "default.project.json")
    assert rp.file_inst["src/server/Combat.server.luau"] == "ServerScriptService/Server/Combat"
    assert rp.insts["ServerScriptService/Server/Combat"].class_name == "Script"
    assert rp.insts["StarterPlayer/StarterPlayerScripts/Client/Input"].class_name == "LocalScript"
    assert rp.meta_for["src/server/Combat.meta.json"] == "src/server/Combat.server.luau"


def test_luau_requires_and_wires() -> None:
    src = (FIXTURES / "roblox_min/src/server/Combat.server.luau").read_bytes()
    lf = parse_luau(src, "ServerScriptService/Server/Combat", "Combat")
    assert [f.qualname for f in lf.funcs] == ["Combat.ApplyDamage", "onDamage"]
    assert lf.top is not None
    assert lf.top.requires[0].ref.path == "ReplicatedStorage/Shared/Util"
    w = lf.top.wires[0]
    assert (w.ref.path, w.mode, w.member, w.handler) == (
        "ReplicatedStorage/Remotes/DamageEvent",
        "listen",
        "OnServerEvent",
        "onDamage",
    )
    assert syntax_ok(src) and not syntax_ok(b"local function (")


def test_graph(rstore: Store) -> None:
    assert edges_from(rstore, f"{COMBAT}::onDamage", "BINDS_EVENT") == [(DAMAGE, "likely")]
    # the client reaches the remote through WaitForChild strings
    hit = edges_from(rstore, "roblox://script/src/client/Input.client.luau::onHit", "BINDS_EVENT")
    assert hit == [(DAMAGE, "dynamic_suspect")]
    imports = edges_from(rstore, "roblox://asset/src/server/Combat.server.luau", "IMPORTS")
    assert imports == [(inst_uri("ReplicatedStorage/Shared/Util"), "confirmed")]
    calls = edges_from(rstore, f"{COMBAT}::Combat.ApplyDamage", "CALLS")
    assert ("roblox://script/src/shared/Util.luau::Util.clamp", "likely") in calls
    combat = node_id(rstore, inst_uri("ServerScriptService/Server/Combat"))
    props = dict(
        rstore.conn.execute(
            "SELECT prop_key, value_text FROM props WHERE node_id=?", (combat,)
        ).fetchall()
    )
    assert props["attr:BaseDamage"] == "10"
    node_id(rstore, "roblox://place/places/Lobby.rbxlx::Workspace/Greeter")
    node_id(rstore, inst_uri("ReplicatedStorage/Shared/Settings/Difficulty"))


def _update(store: Store, root: Path) -> tuple[list[str], list[str], list[str]]:
    adapter = make_adapter(store, root)
    states = store.file_states()
    cs = adapter.scan_changes(states)
    run_update(store, adapter, full=False)
    return cs.added, cs.modified, cs.removed


def test_meta_change_reextracts_only_its_script(rstore: Store, rbx: Path) -> None:
    meta = rbx / "src/server/Combat.meta.json"
    meta.write_text(json.dumps({"attributes": {"BaseDamage": 25}}), encoding="utf-8")
    added, modified, removed = _update(rstore, rbx)
    assert (added, modified, removed) == ([], ["src/server/Combat.server.luau"], [])
    combat = node_id(rstore, inst_uri("ServerScriptService/Server/Combat"))
    row = rstore.conn.execute(
        "SELECT value_text FROM props WHERE node_id=? AND prop_key='attr:BaseDamage'", (combat,)
    ).fetchone()
    assert row[0] == "25"


def test_new_file_moves_the_tree(rstore: Store, rbx: Path) -> None:
    (rbx / "src/shared/Extra.luau").write_text("return {}\n", encoding="utf-8")
    added, modified, removed = _update(rstore, rbx)
    assert added == ["src/shared/Extra.luau"]
    assert "default.project.json" in modified and "src/server/Combat.server.luau" in modified
    node_id(rstore, inst_uri("ReplicatedStorage/Shared/Extra"))
    (rbx / "src/client/Input.client.luau").unlink()
    added, modified, removed = _update(rstore, rbx)
    assert removed == ["src/client/Input.client.luau"]
    gone = rstore.conn.execute(
        "SELECT 1 FROM nodes WHERE uri=?",
        (inst_uri("StarterPlayer/StarterPlayerScripts/Client/Input"),),
    ).fetchone()
    assert gone is None


def test_errors_map_to_scripts(rbx: Path) -> None:
    (rbx / ".eic").mkdir(exist_ok=True)
    line = {
        "kind": "runtime",
        "message": "ServerScriptService.Server.Combat:9: attempt to index nil with 'Health'",
        "stack": "Script 'ServerScriptService.Server.Combat', Line 9",
    }
    (rbx / ".eic/errors.jsonl").write_text(json.dumps(line) + "\n", encoding="utf-8")
    errs = RobloxAdapter(rbx).collect_errors()
    assert (errs[0].file, errs[0].line) == ("src/server/Combat.server.luau", 9)


def test_studio_plugin_is_valid_luau() -> None:
    plugin = Path(__file__).parents[1] / "plugins" / "roblox" / "EicPlugin.server.luau"
    assert syntax_ok(plugin.read_bytes())


def test_orphan_meta_then_script(rstore: Store, rbx: Path) -> None:
    meta = rbx / "src/shared/Later.meta.json"
    meta.write_text(json.dumps({"attributes": {"X": 1}}), encoding="utf-8")
    _update(rstore, rbx)
    assert (
        rstore.conn.execute(
            "SELECT 1 FROM nodes WHERE source_path='src/shared/Later.meta.json'"
        ).fetchone()
        is None
    )
    (rbx / "src/shared/Later.luau").write_text("return {}\n", encoding="utf-8")
    _update(rstore, rbx)
    later = node_id(rstore, inst_uri("ReplicatedStorage/Shared/Later"))
    row = rstore.conn.execute(
        "SELECT value_text FROM props WHERE node_id=? AND prop_key='attr:X'", (later,)
    ).fetchone()
    assert row[0] == "1"
