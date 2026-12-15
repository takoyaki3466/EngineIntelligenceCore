"""RobloxAdapter: Rojo projects (``*.project.json``, Luau, ``*.meta.json``, ``*.model.json``)
and ``*.rbxlx`` places, read offline. Studio-only state comes through the inbox (P5).

URIs: instances ``roblox://place/game::ReplicatedStorage/Remotes/DamageEvent`` (Rojo) or
``roblox://place/<file.rbxlx>::Workspace/Part``; functions
``roblox://script/src/server/Combat.server.luau::Combat.ApplyDamage``; files
``roblox://asset/<path>``.
"""

from __future__ import annotations

import os
import re
from pathlib import Path, PurePosixPath
from typing import Any

from eic.adapters.base import (
    ChangeSet,
    EdgeSpec,
    EngineAdapter,
    EngineInfo,
    FileState,
    GraphDelta,
    NodeSpec,
    NormalizedError,
    PropSpec,
    UnitDelta,
    group_changes,
    read_text,
    sha256_text,
    stat_scan,
)
from eic.adapters.roblox import rojo
from eic.adapters.roblox.luau import InstRef, LuauFile, LuauFunc, parse_luau
from eic.adapters.roblox.rbxlx import parse_rbxlx
from eic.uri import make_uri

ENGINE = "roblox"
GAME = "game"
EXTS = (".luau", ".lua", ".json", ".rbxlx")
SIGNAL_CLASSES = {
    "RemoteEvent",
    "UnreliableRemoteEvent",
    "RemoteFunction",
    "BindableEvent",
    "BindableFunction",
}
_ERR_LOC = re.compile(r"^\s*([A-Za-z_][\w.]*):(\d+):", re.M)


def inst_uri(path: str, place: str = GAME) -> str:
    """URI of an instance in the Rojo place (or in a ``.rbxlx`` file)."""
    return make_uri(ENGINE, "place", place, path)


class RobloxAdapter(EngineAdapter):
    """Offline Roblox (Rojo) project reader."""

    engine = ENGINE

    def __init__(self, root: Path) -> None:
        super().__init__(root)
        self._rp: rojo.RojoProject | None = None

    @classmethod
    def detect(cls, project_root: Path) -> EngineInfo | None:
        projects = rojo.find_projects(project_root)
        if projects:
            rp = rojo.load(project_root, projects[0])
            return EngineInfo(
                ENGINE, "rojo", project_root, {"project": projects[0], "name": rp.name}
            )
        places = list(project_root.glob("*.rbxlx")) + list(project_root.glob("*/*.rbxlx"))
        if places:
            return EngineInfo(ENGINE, "rbxlx", project_root, {"places": len(places)})
        return None

    def project(self) -> rojo.RojoProject:
        if self._rp is None:
            names = rojo.find_projects(self.root)
            self._rp = rojo.load(self.root, names[0]) if names else rojo.RojoProject("", "")
        return self._rp

    # --- scanning -----------------------------------------------------------
    def _files(self) -> list[str]:
        out: list[str] = []
        for dirpath, dirnames, filenames in os.walk(self.root):
            dirnames[:] = sorted(
                d for d in dirnames if d not in rojo.SKIP_DIRS and not d.startswith(".")
            )
            rel_dir = Path(dirpath).relative_to(self.root).as_posix()
            for f in filenames:
                if f.endswith(EXTS):
                    out.append(f if rel_dir == "." else f"{rel_dir}/{f}")
        return sorted(out)

    def _unit_fn(self, files: list[str]) -> Any:
        rp = self.project()
        fp_key = f"{rp.project}.fingerprint" if rp.project else ""
        known = set(files)

        def unit(rel: str) -> str:
            if rel == fp_key:
                return rp.project
            if rel in rp.meta_for and rp.meta_for[rel]:
                return rp.meta_for[rel]
            if rel.endswith(".meta.json"):  # a meta whose script went away: guess its old unit
                stem = PurePosixPath(rel).name[: -len(".meta.json")]
                parent = str(PurePosixPath(rel).parent)
                for other in known:
                    sc = rojo.script_class(PurePosixPath(other).name)
                    if sc and sc[0] == stem and str(PurePosixPath(other).parent) == parent:
                        return other
            return rel

        return unit

    def scan_changes(self, since_state: dict[str, FileState], full: bool = False) -> ChangeSet:
        self._rp = None
        rp = self.project()
        files = self._files()
        now = stat_scan(self.root, files, since_state)
        units: dict[str, list[str]] = {}
        unit = self._unit_fn(files + list(since_state))
        for f in files:
            u = unit(f)
            if u == f and f.endswith(".meta.json"):
                # a meta without a script (or a folder's init.meta.json) is never its own
                # unit: otherwise it would be orphaned when its script appears beside it
                continue
            units.setdefault(u, []).append(f)
        if rp.project:
            key = f"{rp.project}.fingerprint"
            now[key] = (0, 0, rp.fingerprint)
            units.setdefault(rp.project, []).append(key)
        cs = group_changes(units, since_state, now, full, unit)
        if rp.project and rp.project in cs.changed and not full:
            # the instance tree moved: every unit's instance paths may have changed
            cs.modified = sorted(set(units) - set(cs.added))
        return cs

    # --- extraction ---------------------------------------------------------
    def extract(self, change_set: ChangeSet) -> GraphDelta:
        self._rp = None
        delta = GraphDelta(removed=list(change_set.removed))
        for unit in change_set.changed:
            delta.units[unit] = self._extract_unit(unit)
        return delta

    def _asset(self, unit: str, attrs: dict[str, Any]) -> NodeSpec:
        ext = (
            "".join(PurePosixPath(unit).suffixes[-2:])
            if unit.endswith(".json")
            else (PurePosixPath(unit).suffix)
        )
        a: dict[str, Any] = {"ext": ext, **attrs}
        return NodeSpec("asset", make_uri(ENGINE, "asset", unit), PurePosixPath(unit).name,
                        0, 0, "", a)  # fmt: skip

    def _extract_unit(self, unit: str) -> UnitDelta:
        rp = self.project()
        ud = UnitDelta()
        path = self.root / unit
        if not path.is_file():
            return ud
        text, ok = read_text(path)
        if unit == rp.project:
            self._project_unit(rp, ud, text)
        elif unit.endswith(".rbxlx"):
            self._rbxlx_unit(unit, text, ud)
        elif unit.endswith(".model.json"):
            asset = self._asset(unit, {})
            ud.nodes.append(asset)
            inst_path = rp.file_inst.get(unit)
            if inst_path is not None:
                for inst in rojo.model_insts(self.root, unit, inst_path):
                    self._inst_node(ud, inst.path, inst.class_name, inst.props, inst.attrs, unit)
                    for ch in inst.children:
                        ud.edges.append(
                            EdgeSpec(
                                inst_uri(inst.path), "CONTAINS", {"uri": inst_uri(ch)}, "model"
                            )
                        )
                ud.edges.append(
                    EdgeSpec(
                        inst_uri(inst_path), "REFS_ASSET", {"uri": asset.uri}, f"source {unit}"
                    )
                )
            asset.content_hash = sha256_text(text)
        elif unit.endswith((".luau", ".lua")):
            self._script_unit(rp, unit, text, ud)
        else:
            ud.nodes.append(self._asset(unit, {}))
            ud.nodes[-1].content_hash = sha256_text(text)
        if not ok and ud.nodes:
            ud.nodes[0].attrs["unindexed"] = True
        return ud

    def _inst_node(
        self,
        ud: UnitDelta,
        path: str,
        cls: str,
        props: dict[str, Any],
        attrs: dict[str, Any],
        source: str,
        place: str = GAME,
    ) -> str:
        uri = inst_uri(path, place)
        name = path.rsplit("/", 1)[-1] or place
        a = {"path": path, "class_name": cls}
        h = sha256_text(f"{cls}|{sorted(props.items())}|{sorted(attrs.items())}|{source}")
        kind = "signal" if cls in SIGNAL_CLASSES else "scene_node"
        ud.nodes.append(NodeSpec(kind, uri, name, 0, 0, h, a))
        for k, v in props.items():
            ud.props.append(PropSpec(uri, k, rojo.value_text(v)))
        for k, v in attrs.items():
            ud.props.append(PropSpec(uri, f"attr:{k}", rojo.value_text(v)))
        return uri

    def _project_unit(self, rp: rojo.RojoProject, ud: UnitDelta, text: str) -> None:
        asset = self._asset(rp.project, {"scene": True, "project": rp.name})
        asset.content_hash = sha256_text(text + rp.fingerprint)
        ud.nodes.append(asset)
        for path, inst in sorted(rp.insts.items()):
            if path and not inst.source:
                self._inst_node(ud, path, inst.class_name, inst.props, inst.attrs, "")
        top = rp.insts.get("")
        for ch in top.children if top else []:
            ud.edges.append(EdgeSpec(asset.uri, "CONTAINS", {"uri": inst_uri(ch)}, "project tree"))
        for path, inst in rp.insts.items():
            if path and not inst.source:
                for ch in inst.children:
                    ud.edges.append(
                        EdgeSpec(inst_uri(path), "CONTAINS", {"uri": inst_uri(ch)}, "project tree")
                    )

    def _script_unit(self, rp: rojo.RojoProject, unit: str, text: str, ud: UnitDelta) -> None:
        asset = self._asset(unit, {})
        asset.content_hash = sha256_text(text)
        ud.nodes.append(asset)
        inst_path = rp.file_inst.get(unit)
        stem = PurePosixPath(unit).name.split(".")[0]
        if inst_path is not None:
            inst = rp.insts[inst_path]
            props: dict[str, Any] = dict(inst.props)
            attrs: dict[str, Any] = dict(inst.attrs)
            for meta, target in rp.meta_for.items():
                if target == unit:
                    mp, ma = rojo.meta_props(self.root, meta)
                    props.update(mp)
                    attrs.update(ma)
            iu = self._inst_node(ud, inst_path, inst.class_name, props, attrs, unit)
            ud.edges.append(EdgeSpec(iu, "REFS_ASSET", {"uri": asset.uri}, f"source {unit}"))
            for ch in inst.children:  # an init script's folder children
                ud.edges.append(EdgeSpec(iu, "CONTAINS", {"uri": inst_uri(ch)}, "folder"))
            stem = inst_path.rsplit("/", 1)[-1]
        lf = parse_luau(text.encode("utf-8"), inst_path or "", stem)
        if lf.has_errors:
            asset.attrs["parse_errors"] = True
        self._luau(unit, lf, asset.uri, ud, unit, 0, GAME)

    def _luau(
        self,
        unit: str,
        lf: LuauFile,
        asset_uri: str,
        ud: UnitDelta,
        file_rel: str,
        line_offset: int,
        place: str,
        prefix: str = "",
    ) -> None:
        seen: dict[str, int] = {}
        local: dict[str, str] = {}
        funcs: list[tuple[LuauFunc, str]] = []
        for f in lf.funcs:
            n = seen.get(f.qualname, 0)
            seen[f.qualname] = n + 1
            qual = prefix + f.qualname + (f"[{n}]" if n else "")
            uri = make_uri(ENGINE, "script", file_rel, qual)
            ud.nodes.append(
                NodeSpec(
                    "symbol",
                    uri,
                    f.name,
                    f.line_start + line_offset,
                    f.line_end + line_offset,
                    f.hash,
                    {
                        "symbol_kind": "method",
                        "owner": f.owner,
                        "qualname": qual,
                        "signature": f.signature,
                        "language": "luau",
                    },
                )
            )
            ud.edges.append(EdgeSpec(asset_uri, "CONTAINS", {"uri": uri}, "declaration"))
            local.setdefault(f.name, uri)
            funcs.append((f, uri))
        if lf.top is not None:
            funcs.append((lf.top, asset_uri))
        for f, src in funcs:
            for c in f.calls:
                target: dict[str, Any] = {
                    "method": c.name,
                    "caller": f.owner,
                    "receiver": c.receiver,
                }
                if not c.receiver and c.name in local:
                    target = {"uri": local[c.name]}
                ud.edges.append(
                    EdgeSpec(
                        src,
                        "CALLS",
                        target,
                        f"call {unit}:{c.line + line_offset}",
                        confidence="likely" if "uri" in target else "",
                        attrs={"line": c.line + line_offset},
                    )  # fmt: skip
                )
            for r in f.requires:
                t, conf = self._ref_target(r.ref, place)
                ud.edges.append(
                    EdgeSpec(
                        src,
                        "IMPORTS",
                        t,
                        f"{r.text} {unit}:{r.line + line_offset}",
                        confidence=conf,
                        attrs={"line": r.line + line_offset},
                    )  # fmt: skip
                )
            for w in f.wires:
                t, conf = self._ref_target(w.ref, place, wire=True)
                origin = local.get(w.handler, src) if w.handler else src
                ud.edges.append(
                    EdgeSpec(
                        origin,
                        "BINDS_EVENT",
                        t,
                        f"{w.text} {unit}:{w.line + line_offset}",
                        confidence=conf,
                        attrs={"mode": w.mode, "member": w.member, "line": w.line + line_offset},
                    )
                )

    @staticmethod
    def _ref_target(ref: InstRef, place: str, wire: bool = False) -> tuple[dict[str, Any], str]:
        """Edge target and confidence hint: a static path is a name match (``likely`` for
        wiring, ``confirmed`` for require); a string lookup is ``dynamic_suspect``."""
        if ref.path is not None:
            conf = "dynamic_suspect" if ref.via_string else ("likely" if wire else "")
            return {"uri": inst_uri(ref.path, place)}, conf
        if ref.dynamic:
            return {"dynamic": ref.dynamic, "api": "WaitForChild"}, "dynamic_suspect"
        return {"expr": "unknown instance expression"}, ""

    def _rbxlx_unit(self, unit: str, text: str, ud: UnitDelta) -> None:
        asset = self._asset(unit, {"scene": True})
        asset.content_hash = sha256_text(text)
        ud.nodes.append(asset)
        try:
            items = parse_rbxlx(text)
        except ValueError:
            asset.attrs["unindexed"] = True
            return
        top = {i.path for i in items if "/" not in i.path}
        for it in items:
            uri = self._inst_node(ud, it.path, it.class_name, it.props, {}, unit, unit)
            if it.path in top:
                ud.edges.append(EdgeSpec(asset.uri, "CONTAINS", {"uri": uri}, "rbxlx"))
            for ch in it.children:
                ud.edges.append(EdgeSpec(uri, "CONTAINS", {"uri": inst_uri(ch, unit)}, "rbxlx"))
            if it.source is not None:
                lf = parse_luau(it.source.encode("utf-8"), it.path, it.path.rsplit("/", 1)[-1])
                off = max(0, it.source_line - 1)
                self._luau(unit, lf, uri, ud, unit, off, unit, prefix=f"{it.path}/")

    # --- patches (P6) -------------------------------------------------------
    def plan_patch(self, patch_spec: Any) -> Any:
        from eic.adapters.roblox import patch

        return patch.plan(self.root, patch_spec)

    def verify_patch(self, patch_result: Any) -> Any:
        from eic.adapters.roblox import patch

        return patch.check(patch_result)

    # --- errors -------------------------------------------------------------
    def collect_errors(self) -> list[NormalizedError]:
        """``.eic/errors.jsonl`` (written by ``eic inbox-serve``); ``Script.Path:12:`` in a
        message or stack is mapped to the script file."""
        errs = super().collect_errors()
        rp = self.project()
        by_inst = {p.replace("/", "."): f for f, p in rp.file_inst.items()}
        for e in errs:
            if e.file:
                continue
            for m in _ERR_LOC.finditer(e.message + "\n" + e.stack):
                dotted = m.group(1).removeprefix("game.")
                if dotted in by_inst:
                    e.file, e.line = by_inst[dotted], int(m.group(2))
                    break
        return errs
