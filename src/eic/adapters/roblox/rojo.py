"""Rojo project files: ``*.project.json`` tree, ``$path`` mounts, ``*.meta.json``,
``*.model.json``, and the file -> instance-path mapping.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from eic.adapters.base import read_text, sha256_text

SCRIPT_EXTS = (".luau", ".lua")
SKIP_DIRS = {".git", ".eic", "node_modules", "Packages", "DevPackages", "out", "build"}


@dataclass
class Inst:
    """One instance known from files: its path, class and where it comes from."""

    path: str  # "ReplicatedStorage/Remotes/DamageEvent"
    class_name: str
    source: str  # project-relative file that defines it ("" for the project tree)
    props: dict[str, Any] = field(default_factory=dict)
    attrs: dict[str, Any] = field(default_factory=dict)
    children: list[str] = field(default_factory=list)  # child instance paths


@dataclass
class RojoProject:
    """The instance map of a Rojo project."""

    project: str
    name: str
    insts: dict[str, Inst] = field(default_factory=dict)
    file_inst: dict[str, str] = field(default_factory=dict)  # script/model file -> inst path
    meta_for: dict[str, str] = field(default_factory=dict)  # meta.json -> script file / ""
    fingerprint: str = ""

    def add(self, inst: Inst, parent: str | None) -> None:
        self.insts[inst.path] = inst
        if (
            parent is not None
            and parent in self.insts
            and inst.path not in self.insts[parent].children
        ):
            self.insts[parent].children.append(inst.path)


def script_class(filename: str) -> tuple[str, str] | None:
    """(instance name, class) of a script file name, or None."""
    for ext in SCRIPT_EXTS:
        if filename.endswith(ext):
            stem = filename[: -len(ext)]
            if stem.endswith(".server"):
                return stem[:-7], "Script"
            if stem.endswith(".client"):
                return stem[:-7], "LocalScript"
            return stem, "ModuleScript"
    return None


def _load_json(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(read_text(path)[0])
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def find_projects(root: Path) -> list[str]:
    """Project files at the root (``default.project.json`` first)."""
    names = sorted(p.name for p in root.glob("*.project.json"))
    names.sort(key=lambda n: n != "default.project.json")
    return names


def load(root: Path, project: str) -> RojoProject:
    """Build the instance map from the project tree and its ``$path`` mounts."""
    data = _load_json(root / project)
    rp = RojoProject(project, str(data.get("name", "")))
    listing: list[str] = []
    tree = data.get("tree", {})
    if isinstance(tree, dict):
        rp.add(Inst("", str(tree.get("$className", "DataModel")), ""), None)
        for key, sub in tree.items():
            if not key.startswith("$") and isinstance(sub, dict):
                _tree(root, rp, key, sub, "", listing)
    rp.fingerprint = sha256_text("\n".join(sorted(listing)))
    return rp


def _tree(
    root: Path, rp: RojoProject, name: str, node: dict[str, Any], parent: str, listing: list[str]
) -> None:
    path = f"{parent}/{name}" if parent else name
    cls = str(node.get("$className", "") or ("Folder" if "$path" in node else name))
    inst = Inst(path, cls, "")
    props = node.get("$properties", {})
    if isinstance(props, dict):
        inst.props.update(props)
    attrs = node.get("$attributes", {})
    if isinstance(attrs, dict):
        inst.attrs.update(attrs)
    rp.add(inst, parent)
    mount = node.get("$path")
    if isinstance(mount, str):
        _mount(root, rp, mount.replace("\\", "/").strip("/"), path, listing)
    for key, sub in node.items():
        if not key.startswith("$") and isinstance(sub, dict):
            _tree(root, rp, key, sub, path, listing)


def _mount(root: Path, rp: RojoProject, rel: str, path: str, listing: list[str]) -> None:
    full = root / rel
    listing.append(rel + ("/" if full.is_dir() else ""))
    if full.is_file():
        sc = script_class(full.name)
        if sc:
            rp.insts[path].class_name = sc[1]
            rp.insts[path].source = rel
            rp.file_inst[rel] = path
        return
    if not full.is_dir():
        return
    entries = sorted(p for p in full.iterdir() if p.name not in SKIP_DIRS)
    init: Path | None = None
    for p in entries:
        s = script_class(p.name) if p.is_file() else None
        if s is not None and s[0] == "init":
            init = p
            break
    if init is not None:
        sc = script_class(init.name) or ("init", "ModuleScript")
        rp.insts[path].class_name = sc[1]
        rp.insts[path].source = f"{rel}/{init.name}"
        rp.file_inst[f"{rel}/{init.name}"] = path
        listing.append(f"{rel}/{init.name}")
    for p in entries:
        child_rel = f"{rel}/{p.name}"
        if p == init:
            continue
        if p.is_dir():
            child = f"{path}/{p.name}"
            rp.add(Inst(child, "Folder", ""), path)
            _mount(root, rp, child_rel, child, listing)
            continue
        listing.append(child_rel)
        sc = script_class(p.name)
        if sc:
            child = f"{path}/{sc[0]}"
            rp.add(Inst(child, sc[1], child_rel), path)
            rp.file_inst[child_rel] = child
        elif p.name.endswith(".model.json"):
            child = f"{path}/{p.name[: -len('.model.json')]}"
            rp.add(Inst(child, "Model", child_rel), path)
            rp.file_inst[child_rel] = child
        elif p.name.endswith(".meta.json"):
            stem = p.name[: -len(".meta.json")]
            if stem == "init":
                rp.meta_for[child_rel] = rp.insts[path].source  # the folder's init script
                continue
            target = next(
                (
                    f"{rel}/{q.name}"
                    for q in entries
                    if q.is_file() and (s := script_class(q.name)) and s[0] == stem
                ),
                "",
            )
            rp.meta_for[child_rel] = target


def meta_props(root: Path, rel: str) -> tuple[dict[str, Any], dict[str, Any]]:
    """(properties, attributes) of a ``*.meta.json``."""
    data = _load_json(root / rel)
    props = data.get("properties", {})
    attrs = data.get("attributes", {})
    return (props if isinstance(props, dict) else {}), (attrs if isinstance(attrs, dict) else {})


def model_insts(root: Path, rel: str, path: str) -> list[Inst]:
    """Instances of a ``*.model.json`` (the file's own instance first)."""
    data = _load_json(root / rel)
    out: list[Inst] = []

    def walk(node: dict[str, Any], p: str) -> None:
        inst = Inst(p, str(node.get("className", node.get("ClassName", "Model"))), rel)
        props = node.get("properties", node.get("Properties", {}))
        attrs = node.get("attributes", node.get("Attributes", {}))
        if isinstance(props, dict):
            inst.props.update(props)
        if isinstance(attrs, dict):
            inst.attrs.update(attrs)
        out.append(inst)
        for ch in node.get("children", node.get("Children", [])) or []:
            if isinstance(ch, dict):
                c = f"{p}/{ch.get('name', ch.get('Name', '?'))}"
                inst.children.append(c)
                walk(ch, c)

    walk(data, path)
    return out


def value_text(v: Any) -> str:
    """A property value as text (JSON for objects)."""
    if isinstance(v, str):
        return v
    return json.dumps(v, ensure_ascii=False, sort_keys=True)
