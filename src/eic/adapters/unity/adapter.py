"""UnityAdapter: detect, scan_changes, extract, read_l3 (errors come in P3)."""

from __future__ import annotations

import fnmatch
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
    UnitDelta,
    group_changes,
    read_text,
    sha256_text,
    stat_scan,
    unit_of,
)
from eic.adapters.unity.csharp import parse_csharp
from eic.adapters.unity.errors import read_unity_errors
from eic.adapters.unity.guid import (
    BUILTIN_PREFIXES,
    BUILTIN_SCRIPT_GUIDS,
    EXTERNAL_TYPES,
    read_guid,
)
from eic.adapters.unity.scene import SceneContext, SceneResult, extract_scene
from eic.adapters.unity.yaml_doc import parse_documents
from eic.config import load_config
from eic.graph.resolve import METHOD_APIS, Externals
from eic.uri import make_uri

CONTENT_EXTS = {".cs", ".unity", ".prefab", ".asset"}
YAML_DOMAINS = {".unity": "scene", ".prefab": "prefab", ".asset": "asset"}
VERSION_LINE = re.compile(r"^m_EditorVersion:\s*(\S+)", re.M)


class UnityAdapter(EngineAdapter):
    """Offline Unity project reader."""

    engine = "unity"

    def __init__(self, root: Path) -> None:
        super().__init__(root)
        self._guid_path: dict[str, str] = {}
        self._prefab_cache: dict[str, SceneResult | None] = {}
        self._in_progress: set[str] = set()

    @classmethod
    def detect(cls, project_root: Path) -> EngineInfo | None:
        pv = project_root / "ProjectSettings" / "ProjectVersion.txt"
        if not (project_root / "Assets").is_dir() or not pv.is_file():
            return None
        m = VERSION_LINE.search(read_text(pv)[0])
        return EngineInfo("unity", m.group(1) if m else "unknown", project_root)

    def externals(self) -> Externals:
        return Externals(set(EXTERNAL_TYPES), dict(BUILTIN_SCRIPT_GUIDS), BUILTIN_PREFIXES)

    def plan_patch(self, patch_spec: Any) -> Any:
        from eic.adapters.unity import patch

        return patch.plan(self.root, patch_spec)

    def verify_patch(self, patch_result: Any) -> Any:
        from eic.adapters.unity import patch

        return patch.check(patch_result)

    def collect_errors(self) -> list[NormalizedError]:
        return read_unity_errors(self.root)

    def current_error_count(self) -> int:
        return sum(e.count for e in read_unity_errors(self.root, current_only=True))

    # --- scanning -----------------------------------------------------------
    def _files(self) -> list[str]:
        exclude = list(load_config(self.root).get("exclude", []))
        out: list[str] = []
        assets = self.root / "Assets"
        for dirpath, dirnames, filenames in os.walk(assets):
            rel_dir = Path(dirpath).relative_to(self.root).as_posix()
            dirnames[:] = [
                d
                for d in dirnames
                if not d.startswith(".") and not _excluded(f"{rel_dir}/{d}/", exclude)
            ]
            for f in filenames:
                rel = f"{rel_dir}/{f}"
                ext = PurePosixPath(f).suffix.lower()
                if ext != ".meta" and ext not in CONTENT_EXTS:
                    continue
                if _excluded(rel, exclude):
                    continue
                if ext == ".meta" and (self.root / rel[:-5]).is_dir():
                    continue
                out.append(rel)
        return sorted(out)

    def scan_changes(self, since_state: dict[str, FileState], full: bool = False) -> ChangeSet:
        files = self._files()
        now = stat_scan(self.root, files, since_state)
        units: dict[str, list[str]] = {}
        for f in files:
            units.setdefault(unit_of(f), []).append(f)
        return group_changes(units, since_state, now, full)

    # --- extraction ---------------------------------------------------------
    def _load_guids(self) -> None:
        self._guid_path.clear()
        self._prefab_cache.clear()
        for rel in self._files():
            if rel.endswith(".meta"):
                g = read_guid(read_text(self.root / rel)[0])
                if g:
                    self._guid_path[g] = rel[:-5]

    def extract(self, change_set: ChangeSet) -> GraphDelta:
        self._load_guids()
        delta = GraphDelta(removed=list(change_set.removed))
        for unit in change_set.changed:
            delta.units[unit] = self._extract_unit(unit)
        return delta

    def _ctx(self) -> SceneContext:
        return SceneContext(self._guid_path.get, self._script_label, self._prefab_object)

    def _script_label(self, guid: str) -> str:
        if guid in BUILTIN_SCRIPT_GUIDS:
            return BUILTIN_SCRIPT_GUIDS[guid].rsplit(".", 1)[-1]
        p = self._guid_path.get(guid)
        return PurePosixPath(p).stem if p and p.endswith(".cs") else "MonoBehaviour"

    def _prefab_object(self, guid: str, file_id: str) -> tuple[str, str] | None:
        path = self._guid_path.get(guid)
        if not path or not path.endswith(".prefab"):
            return None
        if path not in self._prefab_cache:
            if path in self._in_progress:
                return None
            self._in_progress.add(path)
            try:
                text, _ = read_text(self.root / path)
                docs = parse_documents(text)
                self._prefab_cache[path] = (
                    extract_scene(path, "prefab", docs, self._ctx()) if docs else None
                )
            except OSError:
                self._prefab_cache[path] = None
            finally:
                self._in_progress.discard(path)
        res = self._prefab_cache[path]
        return res.objects.get(file_id) if res else None

    def _extract_unit(self, unit: str) -> UnitDelta:
        ud = UnitDelta()
        meta = self.root / (unit + ".meta")
        guid = read_guid(read_text(meta)[0]) if meta.is_file() else None
        ext = PurePosixPath(unit).suffix.lower()
        asset_uri = make_uri("unity", "asset", unit)
        attrs: dict[str, object] = {"ext": ext}
        if guid:
            attrs["guid"] = guid
        asset = NodeSpec(
            "asset", asset_uri, PurePosixPath(unit).name, 0, 0, sha256_text(f"{guid}|{ext}"), attrs
        )
        ud.nodes.append(asset)
        content = self.root / unit
        if ext not in CONTENT_EXTS or not content.is_file():
            return ud
        text, ok = read_text(content)
        if not ok:
            attrs["unindexed"] = True
        if ext == ".cs":
            self._extract_cs(unit, text, asset_uri, ud, attrs)
        else:
            docs = parse_documents(text)
            if not docs:
                attrs["unindexed"] = True  # binary or non-YAML asset
                return ud
            if ext == ".prefab" and unit in self._prefab_cache:
                res = self._prefab_cache[unit]
            else:
                res = extract_scene(unit, YAML_DOMAINS[ext], docs, self._ctx())
            if res is not None:
                ud.nodes += res.delta.nodes
                ud.edges += res.delta.edges
                ud.props += res.delta.props
        asset.content_hash = sha256_text(f"{guid}|{ext}|{sorted(attrs.items())}")
        return ud

    def _extract_cs(
        self, unit: str, text: str, asset_uri: str, ud: UnitDelta, attrs: dict[str, object]
    ) -> None:
        cs = parse_csharp(text.encode("utf-8"))
        if cs.has_errors:
            attrs["parse_errors"] = True
        type_uris: dict[str, str] = {}
        for t in cs.types:
            u = make_uri("unity", "script", unit, t.qualname)
            type_uris[t.qualname] = u
            ud.nodes.append(
                NodeSpec(
                    "symbol",
                    u,
                    t.name,
                    t.line_start,
                    t.line_end,
                    t.hash,
                    {
                        "symbol_kind": t.kind,
                        "namespace": t.namespace,
                        "qualname": t.qualname,
                        "bases": t.bases,
                    },
                )
            )
            outer = t.qualname.rsplit(".", 1)[0] if "." in t.qualname else ""
            ud.edges.append(
                EdgeSpec(type_uris.get(outer, asset_uri), "CONTAINS", {"uri": u}, "declaration")
            )
            for b in t.bases:
                ud.edges.append(
                    EdgeSpec(u, "INHERITS", {"type": b}, f"base_list {unit}:{t.line_start}")
                )
            seen: dict[str, int] = {}
            for m in t.methods:
                n = seen.get(m.name, 0)
                seen[m.name] = n + 1
                qual = f"{t.qualname}.{m.name}" + (f"[{n}]" if n else "")
                mu = make_uri("unity", "script", unit, qual)
                ud.nodes.append(
                    NodeSpec(
                        "symbol",
                        mu,
                        m.name,
                        m.line_start,
                        m.line_end,
                        m.hash,
                        {"symbol_kind": "method", "owner": t.name, "signature": m.signature},
                    )
                )
                ud.edges.append(EdgeSpec(u, "CONTAINS", {"uri": mu}, "declaration"))
                for c in m.calls:
                    target: dict[str, object] = {"method": c.name, "caller": t.name}
                    if c.receiver is not None:
                        target["receiver"] = c.receiver
                        target["on_type"] = c.on_type
                    ud.edges.append(
                        EdgeSpec(
                            mu, "CALLS", target, f"call {unit}:{c.line}", attrs={"line": c.line}
                        )
                    )
                for d in m.dynamic:
                    rel = "CALLS" if d.api in METHOD_APIS else "REFS_ASSET"
                    ud.edges.append(
                        EdgeSpec(
                            mu,
                            rel,
                            {"dynamic": d.name, "api": d.api},
                            f'{d.api}("{d.name}") {unit}:{d.line}',
                            confidence="dynamic_suspect",
                            attrs={"line": d.line},
                        )
                    )


def _excluded(rel: str, patterns: list[str]) -> bool:
    return any(fnmatch.fnmatch(rel, p) or fnmatch.fnmatch(rel + "x", p) for p in patterns)
