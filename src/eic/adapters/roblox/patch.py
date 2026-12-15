"""Roblox (Rojo) patches: ``set_prop`` / ``set_attribute`` written to the JSON file that
defines the instance — the script's ``*.meta.json`` (created when missing), a
``*.model.json`` node, or the ``$properties`` / ``$attributes`` of a ``*.project.json`` tree
node. Instances from ``.rbxlx`` places or Studio exports are not patched.
"""

from __future__ import annotations

import json
from pathlib import Path, PurePosixPath
from typing import Any

from eic.adapters.base import read_text, safe_path
from eic.adapters.roblox import rojo
from eic.patch.plan import FileEdit, PatchInvalid, PatchPlan, PatchUnsupported, PlanRequest
from eic.uri import parse_uri

GAME_PREFIX = "roblox://place/game::"


def _indent(text: str) -> str | int:
    for line in text.splitlines()[1:]:
        if line[:1] == "\t":
            return "\t"
        stripped = len(line) - len(line.lstrip(" "))
        if stripped:
            return stripped
    return 2


def _dump(obj: Any, like: str) -> str:
    nl = "\r\n" if "\r\n" in like else "\n"
    text = json.dumps(obj, indent=_indent(like) if like else 2, ensure_ascii=False)
    return text.replace("\n", nl) + nl


def _load(root: Path, rel: str) -> tuple[dict[str, Any], str | None]:
    p = safe_path(root, rel)
    if not p.is_file():
        return {}, None
    text, _ = read_text(p)
    try:
        data = json.loads(text)
    except ValueError as e:
        raise PatchInvalid(f"{rel} is not valid JSON: {e}") from e
    if not isinstance(data, dict):
        raise PatchInvalid(f"{rel} is not a JSON object")
    return data, text


def _section(node: dict[str, Any], op: str, keys: tuple[str, str]) -> dict[str, Any]:
    """The properties/attributes object of ``node``. An existing spelling wins; a new one
    follows the node's style (``ClassName``/``Children`` -> PascalCase, as Rojo reads both)."""
    key = keys[1] if op == "set_attribute" else keys[0]
    bare = key.lstrip("$")
    prefix = key[: len(key) - len(bare)]
    variants = [key, prefix + bare[0].upper() + bare[1:]]
    for k in variants:
        found = node.get(k)
        if isinstance(found, dict):
            return found
    if not prefix and any(k in node for k in ("ClassName", "Children", "Name", "Properties")):
        key = variants[1]
    node[key] = {}
    sec: dict[str, Any] = node[key]
    return sec


def _model_node(data: dict[str, Any], rel_parts: list[str]) -> dict[str, Any]:
    node = data
    for name in rel_parts:
        kids = node.get("children", node.get("Children", [])) or []
        nxt = next(
            (k for k in kids if isinstance(k, dict) and k.get("name", k.get("Name")) == name), None
        )
        if nxt is None:
            raise PatchInvalid(f"no child {name!r} in the model file")
        node = nxt
    return node


def _tree_node(data: dict[str, Any], parts: list[str]) -> dict[str, Any] | None:
    node = data.get("tree")
    for name in parts:
        if not isinstance(node, dict) or not isinstance(node.get(name), dict):
            return None
        node = node[name]
    return node if isinstance(node, dict) else None


def plan(root: Path, req: PlanRequest) -> PatchPlan:
    spec = req.spec
    if not spec.target_uri.startswith(GAME_PREFIX):
        raise PatchUnsupported(
            "only instances of the Rojo place (roblox://place/game::…) are patched"
        )
    row = req.conn.execute(
        "SELECT source_path FROM nodes WHERE uri=?", (spec.target_uri,)
    ).fetchone()
    if row is not None and str(row[0]).startswith("inbox:"):
        raise PatchUnsupported("the instance comes from a Studio export, not from a project file")
    parsed = parse_uri(spec.target_uri)
    path = parsed.qualname if parsed else ""
    names = rojo.find_projects(root)
    if not names:
        raise PatchUnsupported("no *.project.json: only Rojo projects are patched")
    rp = rojo.load(root, names[0])
    inst = rp.insts.get(path)
    if inst is None and path:  # an instance inside a *.model.json: its nearest model file
        parts = path.split("/")
        for n in range(len(parts) - 1, 0, -1):
            anc = rp.insts.get("/".join(parts[:n]))
            if anc is not None:
                inst = anc if anc.source.endswith(".model.json") else None
                break
    if inst is None or not path:
        raise PatchInvalid(f"{path or spec.target_uri} is not an instance of {rp.project}")
    for op in spec.operations:
        if op.op not in ("set_prop", "set_attribute"):
            raise PatchUnsupported(f"{op.op} is not a Roblox operation (set_prop, set_attribute)")
        if op.args.get("component"):
            raise PatchInvalid("Roblox instances have no components: drop 'component'")

    keys: tuple[str, str]
    if inst.source.endswith(rojo.SCRIPT_EXTS):
        script = PurePosixPath(inst.source)
        sc = rojo.script_class(script.name)
        stem = sc[0] if sc else script.stem
        is_init = script.name.split(".")[0] == "init"
        target = str(script.parent / f"{'init' if is_init else stem}.meta.json")
        data, old = _load(root, target)
        node, keys = data, ("properties", "attributes")
        lock = target if old is not None else inst.source
    elif inst.source.endswith(".model.json"):
        target = inst.source
        data, old = _load(root, target)
        base = rp.file_inst.get(target, path)
        rest = [p for p in path[len(base) :].split("/") if p]
        node, keys, lock = _model_node(data, rest), ("properties", "attributes"), target
    elif inst.source == "":
        target = rp.project
        data, old = _load(root, target)
        found = _tree_node(data, [p for p in path.split("/") if p])
        if found is None:
            raise PatchUnsupported(
                f"{path} is a folder from a $path mount; add an init.meta.json by hand"
            )
        node, keys, lock = found, ("$properties", "$attributes"), target
    else:
        raise PatchUnsupported(f"{inst.source} cannot be patched")

    out = PatchPlan(lock)
    for op in spec.operations:
        sec = _section(node, op.op, keys)
        key = str(op.args["key"])
        before = sec.get(key, "(unset)")
        sec[key] = op.args["value"]
        label = "attribute" if op.op == "set_attribute" else "property"
        out.notes.append(f"{path}: {label} {key}: {json.dumps(before)} -> {json.dumps(sec[key])}")
    unchanged = old is not None and json.loads(old) == data
    out.edits.append(FileEdit(target, old, old if unchanged and old else _dump(data, old or "")))
    return out


def check(edit: FileEdit) -> str | None:
    """Syntax check of a patched JSON file."""
    try:
        data = json.loads(edit.new)
    except ValueError as e:
        return f"JSON no longer parses: {e}"
    return None if isinstance(data, dict) else "not a JSON object"
