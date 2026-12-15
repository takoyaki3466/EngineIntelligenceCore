"""UnrealAdapter: ``*.uproject`` projects read offline.

C++ (``Source/**`` and ``Plugins/*/Source/**``) gives types, reflected members, method
definitions, calls, ``#include`` (IMPORTS between project files) and string asset paths
(``LoadObject(TEXT("/Game/…"))`` → REFS_ASSET, ``dynamic_suspect``). ``.uasset``/``.umap``
are binary: they are ``unindexed`` until the editor plugin exports them to the inbox, whose
records for ``Content/X.uasset`` should contain a root node ``unreal://blueprint/Game/X``
(``unreal://level/Game/X`` for a ``.umap``).

URIs: ``unreal://code/Source/Game/Public/MyCharacter.h::AMyCharacter.TakeHit``,
``unreal://asset/Content/Maps/Arena.umap``.
"""

from __future__ import annotations

import json
import os
from pathlib import Path, PurePosixPath
from typing import Any

from eic import inbox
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
)
from eic.adapters.unreal.cpp import CppFile, parse_cpp
from eic.adapters.unreal.logs import log_files, read_unreal_errors
from eic.graph.resolve import Externals
from eic.uri import make_uri

ENGINE = "unreal"
CODE_EXTS = (".h", ".hpp", ".cpp", ".cc", ".inl")
ASSET_EXTS = (".uasset", ".umap")
PROJECT_EXTS = (".uproject", ".uplugin")
SKIP_DIRS = {
    "Binaries",
    "Intermediate",
    "Saved",
    "DerivedDataCache",
    "node_modules",
    "ThirdParty",
}
SYMBOL_KIND = {"class": "class", "struct": "struct", "enum": "enum", "delegate": "delegate"}
EXTERNAL_TYPES = {
    "UObject", "AActor", "APawn", "ACharacter", "AController", "APlayerController",
    "AAIController", "AGameModeBase", "AGameMode", "AGameStateBase", "AGameState",
    "APlayerState", "AHUD", "AInfo", "UActorComponent", "USceneComponent",
    "UPrimitiveComponent", "UStaticMeshComponent", "USkeletalMeshComponent",
    "UCapsuleComponent", "UBoxComponent", "USphereComponent", "UCameraComponent",
    "USpringArmComponent", "UMovementComponent", "UCharacterMovementComponent",
    "UUserWidget", "UGameInstance", "UAnimInstance", "UDataAsset", "UPrimaryDataAsset",
    "UInterface", "FTableRowBase", "UBlueprintFunctionLibrary", "UDeveloperSettings",
    "UWorldSubsystem", "UGameInstanceSubsystem", "ULocalPlayerSubsystem",
    "UEngineSubsystem", "USaveGame", "UDamageType", "AWorldSettings",
}  # fmt: skip


def code_uri(rel: str, qual: str = "") -> str:
    return make_uri(ENGINE, "code", rel, qual)


def asset_uri(rel: str) -> str:
    return make_uri(ENGINE, "asset", rel)


def game_path(rel: str) -> str:
    """``Content/Maps/Arena.umap`` -> ``/Game/Maps/Arena``; ``Plugins/P/Content/X.uasset``
    -> ``/P/X``."""
    p = PurePosixPath(rel)
    parts = list(p.with_suffix("").parts)
    if parts and parts[0] == "Content":
        return "/Game/" + "/".join(parts[1:])
    if "Content" in parts:
        i = parts.index("Content")
        return f"/{parts[i - 1]}/" + "/".join(parts[i + 1 :])
    return "/" + "/".join(parts)


def export_domain(ext: str) -> str:
    """URI domain of the plugin's root node: ``level`` for maps, ``blueprint`` otherwise."""
    return "level" if ext == ".umap" else "blueprint"


class UnrealAdapter(EngineAdapter):
    """Offline Unreal project reader."""

    engine = ENGINE

    @classmethod
    def detect(cls, project_root: Path) -> EngineInfo | None:
        projects = sorted(project_root.glob("*.uproject"))
        if not projects:
            return None
        version = "unknown"
        details: dict[str, Any] = {"uproject": projects[0].name}
        try:
            data = json.loads(read_text(projects[0])[0])
            version = str(data.get("EngineAssociation") or "unknown")
            details["modules"] = [m.get("Name") for m in data.get("Modules", []) if m]
        except (OSError, ValueError, AttributeError):
            pass
        return EngineInfo(ENGINE, version, project_root, details)

    def plan_patch(self, patch_spec: Any) -> Any:
        from eic.patch.plan import PatchUnsupported

        raise PatchUnsupported(
            "Unreal patches are not supported: .uasset/.umap are binary (edit them in the editor)"
        )

    def externals(self) -> Externals:
        return Externals(set(EXTERNAL_TYPES))

    def error_sources(self) -> list[Path]:
        current, backups = log_files(self.root)
        return [*super().error_sources(), *([current] if current else []), *backups[:1]]

    def collect_errors(self) -> list[NormalizedError]:
        return read_unreal_errors(self.root) + super().collect_errors()

    def current_error_count(self) -> int:
        own = sum(e.count for e in read_unreal_errors(self.root, current_only=True))
        return own + super().current_error_count()

    # --- scanning -----------------------------------------------------------
    def _files(self) -> list[str]:
        out: list[str] = []
        exts = CODE_EXTS + ASSET_EXTS + PROJECT_EXTS
        for dirpath, dirnames, filenames in os.walk(self.root):
            dirnames[:] = sorted(
                d for d in dirnames if d not in SKIP_DIRS and not d.startswith(".")
            )
            rel_dir = Path(dirpath).relative_to(self.root).as_posix()
            for f in filenames:
                if f.endswith(exts) and not f.endswith(".generated.h"):
                    out.append(f if rel_dir == "." else f"{rel_dir}/{f}")
        return sorted(out)

    def scan_changes(self, since_state: dict[str, FileState], full: bool = False) -> ChangeSet:
        files = self._files()
        # a binary asset's state includes its inbox export hash, so a new export
        # re-extracts the asset (``unindexed`` -> exported, CONTAINS to the Blueprint root)
        plain = {k: (v[0], v[1], v[2].split("|")[0]) for k, v in since_state.items()}
        now = stat_scan(self.root, files, plain)
        exports = inbox.known_units(self.root)
        for f in files:
            if f.endswith(ASSET_EXTS) and f in exports:
                m, size, h = now[f]
                now[f] = (m, size, f"{h}|{exports[f] or 'exported'}")
        return group_changes({f: [f] for f in files}, since_state, now, full, lambda r: r)

    # --- extraction ---------------------------------------------------------
    def extract(self, change_set: ChangeSet) -> GraphDelta:
        files = self._files()
        self._headers: dict[str, list[str]] = {}
        for f in files:
            if f.endswith((".h", ".hpp", ".inl")):
                self._headers.setdefault(PurePosixPath(f).name.lower(), []).append(f)
        self._exports = inbox.known_units(self.root)
        delta = GraphDelta(removed=list(change_set.removed))
        for unit in change_set.changed:
            delta.units[unit] = self._extract_unit(unit, change_set.state.get(unit))
        return delta

    def _extract_unit(self, unit: str, state: FileState | None) -> UnitDelta:
        ud = UnitDelta()
        path = self.root / unit
        if not path.is_file():
            return ud
        ext = PurePosixPath(unit).suffix.lower()
        name = PurePosixPath(unit).name
        if ext in ASSET_EXTS:
            gp = game_path(unit)
            exported = unit in self._exports
            attrs: dict[str, Any] = {"ext": ext, "binary": True, "game_path": gp}
            attrs["inbox"] = exported
            if ext == ".umap":
                attrs["scene"] = True
            if not exported:
                attrs["unindexed"] = True
            node = NodeSpec("asset", asset_uri(unit), name, 0, 0, state[2] if state else "", attrs)
            ud.nodes.append(node)
            if exported:
                ud.edges.append(
                    EdgeSpec(
                        node.uri,
                        "CONTAINS",
                        {"uri": make_uri(ENGINE, export_domain(ext), gp.lstrip("/"))},
                        "editor export (inbox)",
                    )
                )
            return ud
        text, ok = read_text(path)
        if ext in PROJECT_EXTS:
            ud.nodes.append(
                NodeSpec("asset", asset_uri(unit), name, 0, 0, sha256_text(text), {"ext": ext})
            )
            return ud
        file_node = NodeSpec(
            "asset", code_uri(unit), name, 0, 0, sha256_text(text), {"ext": ext, "language": "cpp"}
        )
        ud.nodes.append(file_node)
        if not ok:
            file_node.attrs["unindexed"] = True
            return ud
        cf = parse_cpp(text.encode("utf-8"))
        if cf.has_errors:
            file_node.attrs["parse_errors"] = True
        self._code(unit, cf, file_node.uri, ud)
        return ud

    def _include_target(self, unit: str, inc: str) -> str | None:
        cands = self._headers.get(PurePosixPath(inc).name.lower(), [])
        if not cands:
            return None
        if len(cands) > 1:  # prefer the one whose path ends with the include text
            tail = [c for c in cands if c.lower().endswith(inc.lower())]
            same_dir = [c for c in cands if c.startswith(str(PurePosixPath(unit).parent))]
            cands = tail or same_dir or cands
        return cands[0]

    def _code(self, unit: str, cf: CppFile, file_uri: str, ud: UnitDelta) -> None:
        for inc, line in cf.includes:
            target = self._include_target(unit, inc)
            if target and target != unit:
                ud.edges.append(
                    EdgeSpec(
                        file_uri,
                        "IMPORTS",
                        {"uri": code_uri(target)},
                        f'#include "{inc}" {unit}:{line}',
                        attrs={"line": line},
                    )  # fmt: skip
                )
        seen: dict[str, int] = {}
        for s in cf.symbols:
            qual = s.qualname
            n = seen.get(qual, 0)
            seen[qual] = n + 1
            if n:
                qual = f"{qual}[{n}]"
            uri = code_uri(unit, qual)
            attrs: dict[str, Any] = {
                "symbol_kind": SYMBOL_KIND.get(s.kind, "method" if s.kind == "method" else s.kind),
                "owner": s.owner,
                "qualname": qual,
                "signature": s.signature,
                "language": "cpp",
            }
            if s.bases:
                attrs["bases"] = s.bases
            if s.reflected:
                attrs["reflected"] = s.reflected
                attrs["specifiers"] = s.specifiers
            if s.kind == "method":
                attrs["definition"] = s.definition
            ud.nodes.append(
                NodeSpec("symbol", uri, s.name, s.line_start, s.line_end, s.hash, attrs)
            )
            parent = code_uri(unit, s.owner) if s.owner and s.owner in seen else file_uri
            ud.edges.append(EdgeSpec(parent, "CONTAINS", {"uri": uri}, "declaration"))
            for b in s.bases:
                ud.edges.append(
                    EdgeSpec(uri, "INHERITS", {"type": b}, f"{s.name} : {b} {unit}:{s.line_start}")
                )
            for c in s.calls:
                ud.edges.append(
                    EdgeSpec(
                        uri,
                        "CALLS",
                        {"method": c.name, "caller": s.owner, "receiver": c.receiver},
                        f"call {unit}:{c.line}",
                        attrs={"line": c.line},
                    )
                )
            for a in s.assets:
                ud.edges.append(
                    EdgeSpec(
                        uri,
                        "REFS_ASSET",
                        {"game_path": a.path, "api": a.api},
                        f"{a.text} {unit}:{a.line}",
                        confidence="dynamic_suspect",
                        attrs={"line": a.line},
                    )
                )
