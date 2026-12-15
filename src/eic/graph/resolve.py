"""Resolve every edge target to node ids and assign a confidence (re-run on each update)."""

from __future__ import annotations

import json
import sqlite3
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import PurePosixPath
from typing import Any

TYPE_KINDS = ("class", "struct", "interface", "enum", "record")
METHOD_APIS = {
    "SendMessage",
    "SendMessageUpwards",
    "BroadcastMessage",
    "Invoke",
    "InvokeRepeating",
    "CancelInvoke",
    "StartCoroutine",
    "StopCoroutine",
}
TYPE_APIS = {"GetComponent", "AddComponent", "GetComponentInChildren", "GetComponentInParent"}
OBJECT_APIS = {
    "Find",
    "FindWithTag",
    "FindGameObjectWithTag",
    "FindGameObjectsWithTag",
    "WaitForChild",  # Roblox
    "FindFirstChild",
}


@dataclass
class Externals:
    """Names known to live outside the project (engine and runtime libraries)."""

    types: set[str] = field(default_factory=set)
    script_guids: dict[str, str] = field(default_factory=dict)
    builtin_guid_prefixes: tuple[str, ...] = ()

    def guid_name(self, guid: str) -> str | None:
        if guid in self.script_guids:
            return self.script_guids[guid]
        if any(guid.startswith(p) for p in self.builtin_guid_prefixes):
            return "builtin"
        return None


@dataclass
class _Index:
    uri_id: dict[str, int]
    id_uri: dict[int, str]
    guid_asset: dict[str, tuple[int, str]]
    classes: dict[str, list[int]]
    class_bases: dict[str, list[str]]
    file_classes: dict[str, list[tuple[str, int]]]
    methods: dict[str, list[tuple[int, str]]]
    scene_names: dict[str, list[int]]
    game_paths: dict[str, list[int]] = field(default_factory=dict)


def _build_index(conn: sqlite3.Connection) -> _Index:
    ix = _Index(
        {}, {}, {}, defaultdict(list), {}, defaultdict(list), defaultdict(list), defaultdict(list)
    )
    for r in conn.execute("SELECT id, uri, kind, name, source_path, attrs_json FROM nodes"):
        nid, uri = int(r["id"]), str(r["uri"])
        ix.uri_id[uri] = nid
        ix.id_uri[nid] = uri
        a: dict[str, Any] = json.loads(r["attrs_json"])
        kind = r["kind"]
        if kind == "asset" and a.get("game_path"):  # Unreal: /Game/Maps/Arena
            ix.game_paths.setdefault(str(a["game_path"]), []).append(nid)
        if kind == "asset" and a.get("guid"):
            ix.guid_asset[str(a["guid"])] = (nid, str(r["source_path"]))
        elif kind == "symbol":
            sk = a.get("symbol_kind")
            if sk in TYPE_KINDS:
                ix.classes[r["name"]].append(nid)
                ix.class_bases.setdefault(r["name"], list(a.get("bases", [])))
                ix.file_classes[str(r["source_path"])].append((str(r["name"]), nid))
            elif sk == "method":
                ix.methods[r["name"]].append((nid, str(a.get("owner", ""))))
        elif kind in ("scene_node", "signal"):
            ix.scene_names[r["name"]].append(nid)
    return ix


def _methods_in(ix: _Index, cls: str, name: str) -> list[int]:
    """Methods ``name`` declared in ``cls`` or its project base classes."""
    seen: set[str] = set()
    todo = [cls]
    while todo:
        c = todo.pop(0)
        if c in seen or c not in ix.classes:
            continue
        seen.add(c)
        found = [mid for mid, owner in ix.methods.get(name, []) if owner == c]
        if found:
            return found
        todo += ix.class_bases.get(c, [])
    return []


def _script_class(ix: _Index, guid: str) -> tuple[int, str] | None:
    asset = ix.guid_asset.get(guid)
    if asset is None:
        return None
    path = asset[1]
    stem = PurePosixPath(path).stem
    classes = ix.file_classes.get(path, [])
    for name, nid in classes:
        if name == stem:
            return nid, name
    if len(classes) == 1:
        return classes[0][1], classes[0][0]
    return None


Result = tuple[list[int], str, dict[str, Any]]


def _by_count(ids: list[int], unique: str = "likely") -> str:
    return unique if len(ids) == 1 else "guess"


def _resolve_target(ix: _Index, t: dict[str, Any], hint: str, ext: Externals) -> Result:
    if "uri" in t:
        nid = ix.uri_id.get(t["uri"])
        return ([nid], hint or "confirmed", {}) if nid else ([], "unresolved", {})
    if "script_guid" in t and "event_method" not in t:
        g = t["script_guid"]
        sc = _script_class(ix, g)
        if sc:
            return [sc[0]], "confirmed", {}
        name = ext.guid_name(g)
        if name:
            return [], "unresolved", {"external": True, "external_name": name}
        note = "script has no matching class" if g in ix.guid_asset else "guid not in project"
        return [], "unresolved", {"note": note}
    if "guid" in t:
        g = t["guid"]
        if g in ix.guid_asset:
            return [ix.guid_asset[g][0]], "confirmed", {}
        name = ext.guid_name(g)
        if name:
            return [], "unresolved", {"external": True, "external_name": name}
        return [], "unresolved", {"note": "guid not in project"}
    if "event_method" in t:
        method = t["event_method"]
        g = t.get("script_guid", "")
        sc = _script_class(ix, g) if g else None
        if sc:
            found = _methods_in(ix, sc[1], method)
            if found:
                return found, "confirmed", {}
            return [], "unresolved", {"note": f"{sc[1]} has no method {method}"}
        name = ext.guid_name(g) if g else t.get("target_type", "builtin")
        return [], "unresolved", {"external": True, "external_name": name or "unknown"}
    if "type" in t:
        name = t["type"]
        ids = list(ix.classes.get(name, []))
        if ids:
            return ids, _by_count(ids), {}
        if name in ext.types:
            return [], "unresolved", {"external": True}
        return [], "unresolved", {}
    if "game_path" in t:
        gp = str(t["game_path"])
        ids = list(ix.game_paths.get(gp, []))
        if ids:
            return ids, hint or "likely", {}
        if gp.startswith(("/Script/", "/Engine/")):
            return [], "unresolved", {"external": True, "external_name": gp}
        return [], "unresolved", {"note": "asset not in project"}
    if "dynamic" in t:
        name, api = t["dynamic"], t.get("api", "")
        if api in TYPE_APIS:
            ids = list(ix.classes.get(name, []))
        elif api in OBJECT_APIS:
            ids = list(ix.scene_names.get(name.rsplit("/", 1)[-1], []))
        else:
            ids = [mid for mid, _ in ix.methods.get(name, [])]
        return ids, "dynamic_suspect", {}
    if "method" in t:
        return _resolve_call(ix, t, ext)
    return [], "unresolved", {"note": "unknown target"}


def _resolve_call(ix: _Index, t: dict[str, Any], ext: Externals) -> Result:
    name = t["method"]
    caller = t.get("caller", "")
    on_type = t.get("on_type")
    receiver = t.get("receiver")
    if receiver is None:  # unqualified call: own class, then bases
        found = _methods_in(ix, caller, name)
        if found:
            return found, "likely", {}
        return [], "unresolved", {"external": True}
    if on_type:
        if on_type in ix.classes:
            found = _methods_in(ix, on_type, name)
            if found:
                return found, "likely", {}
        return [], "unresolved", {"external": True}
    named = ix.methods.get(name, [])
    cands = [mid for mid, _ in named]
    if cands:
        # one owner (a C++ declaration and its definition, partial classes) is one method
        owners = {owner for _, owner in named}
        return cands, "likely" if len(owners) == 1 else _by_count(cands), {}
    return [], "unresolved", {"external": True}


def resolve_all(conn: sqlite3.Connection, ext: Externals | None = None) -> dict[str, int]:
    """Resolve all edges and prop origins. Runs inside the caller's transaction."""
    ext = ext or Externals()
    conn.execute("DELETE FROM edges WHERE json_extract(attrs_json, '$.derived') = 1")
    ix = _build_index(conn)
    rows = conn.execute("SELECT id, src_id, rel, evidence, attrs_json FROM edges").fetchall()
    derived: list[tuple[int, int, str, str, str, str]] = []
    updates: list[tuple[int | None, str, str, int]] = []
    for r in rows:
        a: dict[str, Any] = json.loads(r["attrs_json"])
        for k in ("external", "external_name", "note", "candidates"):
            a.pop(k, None)
        hint = str(a.get("hint") or "")
        ids, conf, extra = _resolve_target(ix, a.get("target", {}), hint, ext)
        if hint in ("dynamic_suspect", "unindexed"):
            conf = hint
        a.update(extra)
        if len(ids) > 1:
            a["candidates"] = len(ids)
        updates.append((ids[0] if ids else None, conf, json.dumps(a, sort_keys=True), r["id"]))
        for other in ids[1:]:
            da = {"derived": 1, "parent": r["id"], "target": a.get("target", {})}
            derived.append((r["src_id"], other, r["rel"], conf, r["evidence"], json.dumps(da)))
    conn.executemany("UPDATE edges SET dst_id=?, confidence=?, attrs_json=? WHERE id=?", updates)
    conn.executemany(
        "INSERT INTO edges(src_id, dst_id, rel, confidence, evidence, attrs_json) "
        "VALUES(?,?,?,?,?,?)",
        derived,
    )
    conn.execute(
        "UPDATE props SET origin_node_id = (SELECT id FROM nodes WHERE uri = props.origin_uri) "
        "WHERE origin_uri != ''"
    )
    return {"edges": len(rows), "derived": len(derived)}
