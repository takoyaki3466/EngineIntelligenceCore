"""Scenes, Prefabs and ScriptableObject assets -> hierarchy, components, props and wiring."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import PurePosixPath
from typing import Any

from eic.adapters.base import EdgeSpec, NodeSpec, PropSpec, UnitDelta, sha256_text
from eic.adapters.unity.yaml_doc import UnityDoc, is_null_ref, is_ref
from eic.uri import make_uri

GAME_OBJECT, TRANSFORM, MONO_BEHAVIOUR, RECT_TRANSFORM, PREFAB_INSTANCE = 1, 4, 114, 224, 1001
TRANSFORMS = {TRANSFORM, RECT_TRANSFORM}
SKIP_KEYS = {
    "m_ObjectHideFlags",
    "m_CorrespondingSourceObject",
    "m_PrefabInstance",
    "m_PrefabAsset",
    "m_GameObject",
    "m_Enabled",
    "m_EditorHideFlags",
    "m_Script",
    "m_Name",
    "m_EditorClassIdentifier",
    "serializedVersion",
}
DEFAULT_VALUES = {"", "0", "0.0", "[]", "{}"}
MAX_VALUE = 200


@dataclass
class SceneContext:
    """Lookups the scene extractor needs from the rest of the project."""

    asset_path: Callable[[str], str | None]
    script_label: Callable[[str], str]
    prefab_object: Callable[[str, str], tuple[str, str] | None]


@dataclass
class SceneResult:
    """Extraction output plus a fileID -> (uri, label) table (used for prefab overrides)."""

    delta: UnitDelta
    objects: dict[str, tuple[str, str]] = field(default_factory=dict)


def _fid(ref: Any) -> str:
    return str(ref.get("fileID", "0")) if isinstance(ref, dict) else "0"


def _flatten(prefix: str, value: Any, out: list[tuple[str, Any]], depth: int = 0) -> None:
    if depth > 6:
        return
    if isinstance(value, dict) and not is_ref(value):
        if "m_PersistentCalls" in value:
            return
        for k, v in value.items():
            _flatten(f"{prefix}.{k}" if prefix else k, v, out, depth + 1)
    elif isinstance(value, list):
        if value and all(isinstance(v, str) for v in value):
            out.append((prefix, "[" + ", ".join(value) + "]"))
        else:
            for i, v in enumerate(value):
                _flatten(f"{prefix}[{i}]", v, out, depth + 1)
    else:
        out.append((prefix, value))


def _walk_events(prefix: str, value: Any, out: list[tuple[str, dict[str, Any]]]) -> None:
    if isinstance(value, dict):
        pc = value.get("m_PersistentCalls")
        if isinstance(pc, dict) and isinstance(pc.get("m_Calls"), list):
            for call in pc["m_Calls"]:
                if isinstance(call, dict):
                    out.append((prefix, call))
            return
        for k, v in value.items():
            _walk_events(f"{prefix}.{k}" if prefix else k, v, out)
    elif isinstance(value, list):
        for i, v in enumerate(value):
            _walk_events(f"{prefix}[{i}]", v, out)


def extract_scene(unit: str, domain: str, docs: list[UnityDoc], ctx: SceneContext) -> SceneResult:
    """Extract one ``.unity``/``.prefab``/``.asset`` file."""
    asset_uri = make_uri("unity", "asset", unit)
    by_id = {d.file_id: d for d in docs}
    ud = UnitDelta()
    res = SceneResult(ud)

    # Hierarchy keys: GameObject fileIDs and PrefabInstance fileIDs.
    tr_owner: dict[str, str] = {}  # transform fid -> hierarchy key
    for d in docs:
        if d.class_id in TRANSFORMS:
            if d.stripped:
                tr_owner[d.file_id] = _fid(d.body.get("m_PrefabInstance"))
            else:
                tr_owner[d.file_id] = _fid(d.body.get("m_GameObject"))
    go_alias: dict[str, str] = {}  # stripped GameObject fid -> PrefabInstance fid
    for d in docs:
        if d.class_id == GAME_OBJECT and d.stripped:
            go_alias[d.file_id] = _fid(d.body.get("m_PrefabInstance"))

    parent: dict[str, str] = {}
    names: dict[str, str] = {}
    order: list[str] = []
    for d in docs:
        if d.class_id == GAME_OBJECT and not d.stripped:
            names[d.file_id] = str(d.body.get("m_Name", "")) or "GameObject"
            order.append(d.file_id)
        elif d.class_id == PREFAB_INSTANCE:
            mod = d.body.get("m_Modification", {})
            mods = mod.get("m_Modifications", []) if isinstance(mod, dict) else []
            name = ""
            for m in mods if isinstance(mods, list) else []:
                if isinstance(m, dict) and m.get("propertyPath") == "m_Name":
                    name = str(m.get("value", ""))
            if not name:
                src = _src_guid(d)
                p = ctx.asset_path(src) if src else None
                name = PurePosixPath(p).stem if p else "PrefabInstance"
            names[d.file_id] = name
            order.append(d.file_id)
            tp = _fid(mod.get("m_TransformParent")) if isinstance(mod, dict) else "0"
            if tp != "0" and tp in tr_owner:
                parent[d.file_id] = tr_owner[tp]
    for d in docs:
        if d.class_id in TRANSFORMS and not d.stripped:
            go = tr_owner.get(d.file_id, "0")
            father = _fid(d.body.get("m_Father"))
            if go in names and father != "0" and father in tr_owner:
                parent[go] = go_alias.get(tr_owner[father], tr_owner[father])

    # Paths with [n] suffixes for duplicate sibling names.
    seen: dict[tuple[str, str], int] = {}
    seg: dict[str, str] = {}
    for key in order:
        k = (parent.get(key, ""), names[key])
        n = seen.get(k, 0)
        seen[k] = n + 1
        seg[key] = names[key] if n == 0 else f"{names[key]}[{n}]"
    paths: dict[str, str] = {}

    def path_of(key: str, depth: int = 0) -> str:
        if key in paths:
            return paths[key]
        p = parent.get(key)
        if p and p in names and depth < 200:
            full = f"{path_of(p, depth + 1)}/{seg[key]}"
        else:
            full = seg[key]
        paths[key] = full
        return full

    def node_uri(key: str) -> str:
        return make_uri("unity", domain, unit, path_of(key))

    # Component labels (and the table used by inbound references).
    comp_uri: dict[str, str] = {}
    comp_label: dict[str, str] = {}
    comp_owner: dict[str, str] = {}
    for d in docs:
        if d.stripped or d.class_id in (GAME_OBJECT, PREFAB_INSTANCE):
            continue
        go = _fid(d.body.get("m_GameObject"))
        go = go_alias.get(go, go)
        comp_owner[d.file_id] = go
    label_seen: dict[tuple[str, str], int] = {}
    for d in docs:
        if d.file_id not in comp_owner:
            continue
        go = comp_owner[d.file_id]
        if d.class_id == MONO_BEHAVIOUR:
            g = (
                str((d.body.get("m_Script") or {}).get("guid", ""))
                if isinstance(d.body.get("m_Script"), dict)
                else ""
            )
            label = ctx.script_label(g) if g else "MonoBehaviour"
        else:
            label = d.type_name or f"Class{d.class_id}"
        n = label_seen.get((go, label), 0)
        label_seen[(go, label)] = n + 1
        full = label if n == 0 else f"{label}[{n}]"
        comp_label[d.file_id] = label
        if go in names:
            comp_uri[d.file_id] = f"{node_uri(go)}#{full}"
        else:  # ScriptableObject or detached object
            comp_uri[d.file_id] = make_uri("unity", domain, unit, f"#{full}")

    def uri_of(fid: str) -> str | None:
        fid = go_alias.get(fid, fid)
        if fid in names:
            return node_uri(fid)
        if fid in comp_uri:
            return comp_uri[fid]
        if fid in tr_owner and tr_owner[fid] in names:
            return node_uri(tr_owner[fid])
        return None

    for key in order:
        res.objects[key] = (node_uri(key), names[key])
    for fid, u in comp_uri.items():
        res.objects[fid] = (u, comp_label[fid])
    for fid, owner in tr_owner.items():
        if fid not in res.objects and owner in names:
            res.objects[fid] = (
                comp_uri.get(fid, node_uri(owner)),
                comp_label.get(fid, "Transform"),
            )

    # Hierarchy nodes.
    for key in order:
        d = by_id[key]
        u = node_uri(key)
        props: list[PropSpec] = []
        attrs: dict[str, Any] = {"fileID": key, "path": path_of(key)}
        if d.class_id == PREFAB_INSTANCE:
            attrs["prefab_instance"] = True
            src = _src_guid(d)
            attrs["source_guid"] = src
            if src:
                ud.edges.append(
                    EdgeSpec(
                        u,
                        "REFS_ASSET",
                        {"guid": src},
                        "m_SourcePrefab",
                        attrs={"via": "m_SourcePrefab"},
                    )
                )
            props += _overrides(d, u, src, ctx, uri_of, ud)
        elif str(d.body.get("m_IsActive", "1")) == "0":
            props.append(PropSpec(u, "m_IsActive", "0"))
        ud.props += props
        digest = d.text + "".join(f"{p.key}={p.value}" for p in props)
        ud.nodes.append(
            NodeSpec(
                "scene_node", u, names[key], d.line_start, d.line_end, sha256_text(digest), attrs
            )
        )
        p = parent.get(key)
        src_uri = node_uri(p) if p and p in names else asset_uri
        ud.edges.append(EdgeSpec(src_uri, "CONTAINS", {"uri": u}, "hierarchy"))

    # Components.
    for d in docs:
        fid = d.file_id
        if fid not in comp_uri:
            continue
        u = comp_uri[fid]
        go = comp_owner[fid]
        attrs = {"fileID": fid, "type": comp_label[fid], "class_id": d.class_id}
        props = []
        if go in names:
            ud.edges.append(EdgeSpec(node_uri(go), "ATTACHES", {"uri": u}, "m_Component"))
        else:
            ud.edges.append(EdgeSpec(asset_uri, "CONTAINS", {"uri": u}, "asset object"))
        if str(d.body.get("m_Enabled", "1")) == "0":
            props.append(PropSpec(u, "m_Enabled", "0"))
        if d.class_id == MONO_BEHAVIOUR:
            script = d.body.get("m_Script")
            g = str(script.get("guid", "")) if isinstance(script, dict) else ""
            if g:
                attrs["script_guid"] = g
                ud.edges.append(
                    EdgeSpec(
                        u,
                        "REFS_ASSET",
                        {"script_guid": g},
                        f"m_Script guid={g}",
                        attrs={"via": "m_Script"},
                    )
                )
            props += _mb_props(d, u, uri_of, ud)
            for field_path, call in _events(d):
                tfid = _fid(call.get("m_Target"))
                method = str(call.get("m_MethodName", ""))
                if not method:
                    continue
                tdoc = by_id.get(tfid)
                target: dict[str, Any] = {"event_method": method}
                tlabel = comp_label.get(tfid, "")
                if tdoc is not None and tdoc.class_id == MONO_BEHAVIOUR:
                    ts_ = tdoc.body.get("m_Script")
                    if isinstance(ts_, dict) and ts_.get("guid"):
                        target["script_guid"] = str(ts_["guid"])
                elif tdoc is not None:
                    target["target_type"] = tdoc.type_name
                    tlabel = tlabel or tdoc.type_name
                else:
                    tn = str(call.get("m_TargetAssemblyTypeName", "")).split(",")[0]
                    target["target_type"] = tn or "unknown"
                turi = uri_of(tfid)
                if turi:
                    target["target_uri"] = turi
                ev = f"{field_path} -> {tlabel or '?'}.{method}"
                ud.edges.append(EdgeSpec(u, "BINDS_EVENT", target, ev, attrs={"event": field_path}))
        ud.props += props
        digest = d.text + "".join(f"{p.key}={p.value}" for p in props)
        ud.nodes.append(
            NodeSpec(
                "component",
                u,
                comp_label[fid],
                d.line_start,
                d.line_end,
                sha256_text(digest),
                attrs,
            )
        )
    return res


def _src_guid(d: UnityDoc) -> str:
    sp = d.body.get("m_SourcePrefab") or d.body.get("m_ParentPrefab")
    return str(sp.get("guid", "")) if isinstance(sp, dict) else ""


def _events(d: UnityDoc) -> list[tuple[str, dict[str, Any]]]:
    out: list[tuple[str, dict[str, Any]]] = []
    for k, v in d.body.items():
        if k not in SKIP_KEYS:
            _walk_events(k, v, out)
    return out


def _fmt(v: Any) -> str:
    s = str(v)
    return s if len(s) <= MAX_VALUE else s[: MAX_VALUE - 3] + "..."


def _mb_props(
    d: UnityDoc, u: str, uri_of: Callable[[str], str | None], ud: UnitDelta
) -> list[PropSpec]:
    flat: list[tuple[str, Any]] = []
    for k, v in d.body.items():
        if k not in SKIP_KEYS:
            _flatten(k, v, flat)
    props: list[PropSpec] = []
    for key, value in flat:
        if is_ref(value):
            if is_null_ref(value):
                continue
            if value.get("guid"):
                g = str(value["guid"])
                props.append(PropSpec(u, key, f"guid:{g}"))
                ud.edges.append(
                    EdgeSpec(u, "REFS_ASSET", {"guid": g}, f"field {key}", attrs={"field": key})
                )
                continue
            target = uri_of(_fid(value))
            props.append(PropSpec(u, key, f"-> {target or 'fileID:' + _fid(value)}"))
            if target:
                ud.edges.append(
                    EdgeSpec(u, "REFS_ASSET", {"uri": target}, f"field {key}", attrs={"field": key})
                )
            continue
        if isinstance(value, str) and value.strip() in DEFAULT_VALUES:
            continue
        props.append(PropSpec(u, key, _fmt(value)))
    return props


def _overrides(
    d: UnityDoc,
    u: str,
    src_guid: str,
    ctx: SceneContext,
    uri_of: Callable[[str], str | None],
    ud: UnitDelta,
) -> list[PropSpec]:
    mod = d.body.get("m_Modification", {})
    mods = mod.get("m_Modifications", []) if isinstance(mod, dict) else []
    props: list[PropSpec] = []
    for m in mods if isinstance(mods, list) else []:
        if not isinstance(m, dict):
            continue
        prop_path = str(m.get("propertyPath", ""))
        tgt = m.get("target")
        tfid = _fid(tgt)
        tguid = str(tgt.get("guid", src_guid)) if isinstance(tgt, dict) else src_guid
        found = ctx.prefab_object(tguid, tfid) if tguid else None
        origin, label = found if found else ("", "")
        key = f"{label}.{prop_path}" if label else prop_path
        obj = m.get("objectReference")
        value = str(m.get("value", ""))
        if isinstance(obj, dict) and is_ref(obj) and not is_null_ref(obj):
            if obj.get("guid"):
                g = str(obj["guid"])
                value = f"guid:{g}"
                ud.edges.append(
                    EdgeSpec(u, "REFS_ASSET", {"guid": g}, f"override {key}", attrs={"field": key})
                )
            else:
                target = uri_of(_fid(obj))
                value = f"-> {target or 'fileID:' + _fid(obj)}"
                if target:
                    ud.edges.append(
                        EdgeSpec(
                            u,
                            "REFS_ASSET",
                            {"uri": target},
                            f"override {key}",
                            attrs={"field": key},
                        )
                    )
        props.append(PropSpec(u, key, _fmt(value), is_override=True, origin_uri=origin))
    return props
