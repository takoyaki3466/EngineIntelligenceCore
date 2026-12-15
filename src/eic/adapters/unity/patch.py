"""Unity patches as minimal line edits of the scene / prefab YAML.

``set_prop`` replaces the value of a top-level serialized field of one component
(``  key: value``). ``bind_event`` appends a persistent call (void mode) to a UnityEvent
field. Prefab-instance overrides (``m_Modifications``) are not edited.
"""

from __future__ import annotations

import json
import re
import sqlite3
from typing import Any

from eic.adapters.base import read_text, safe_path
from eic.patch.plan import FileEdit, PatchInvalid, PatchPlan, PatchUnsupported, PlanRequest
from eic.patch.spec import Operation

_HEADER = re.compile(r"^--- !u!(\d+) &(-?\d+)( stripped)?\s*$")
_PLAIN = re.compile(r"[A-Za-z0-9_.+\-/ ]*")
_KEY = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_AMBIGUOUS = {"null", "~", "true", "false", "yes", "no", "on", "off"}
CALL_TEMPLATE = """- m_Target: {{fileID: {fid}}}
  m_TargetAssemblyTypeName: {type_name}, Assembly-CSharp
  m_MethodName: {method}
  m_Mode: 1
  m_Arguments:
    m_ObjectArgument: {{fileID: 0}}
    m_ObjectArgumentAssemblyTypeName: UnityEngine.Object, UnityEngine
    m_IntArgument: 0
    m_FloatArgument: 0
    m_StringArgument:
    m_BoolArgument: 0
  m_CallState: 2"""


def _row(conn: sqlite3.Connection, uri: str) -> sqlite3.Row:
    r = conn.execute("SELECT * FROM nodes WHERE uri=?", (uri,)).fetchone()
    if r is None:
        raise PatchInvalid(f"no node {uri}")
    return r


def _attrs(r: sqlite3.Row) -> dict[str, Any]:
    a: dict[str, Any] = json.loads(r["attrs_json"])
    return a


def yaml_value(v: Any) -> str:
    """A value as Unity writes it on one line."""
    if isinstance(v, bool):
        return "1" if v else "0"
    if isinstance(v, int):
        return str(v)
    if isinstance(v, float):
        return repr(v).removesuffix(".0") if v.is_integer() else repr(v)
    if isinstance(v, str):
        if any(ord(ch) < 32 or ord(ch) == 127 for ch in v):
            raise PatchInvalid("string values cannot contain control characters or newlines")
        if v == "":
            return ""
        plain = (
            _PLAIN.fullmatch(v)
            and v.strip() == v
            and not v.startswith(("-", "?"))
            and v.lower() not in _AMBIGUOUS
            and not re.fullmatch(r"[-+]?[0-9.]+(e[-+]?[0-9]+)?", v, re.I)
        )
        return v if plain else "'" + v.replace("'", "''") + "'"
    if isinstance(v, dict):
        bad = [k for k in v if not _KEY.fullmatch(k)]
        if bad:
            raise PatchInvalid(f"object keys must be identifiers: {bad}")
        return "{" + ", ".join(f"{k}: {yaml_value(x)}" for k, x in v.items()) + "}"
    raise PatchUnsupported(
        f"value {v!r} cannot be written to Unity YAML (scalars and flat objects only)"
    )


def _doc_range(lines: list[str], file_id: str) -> tuple[int, int]:
    """[start, end) line indexes of the YAML document ``&file_id`` (header excluded)."""
    start = -1
    for i, line in enumerate(lines):
        m = _HEADER.match(line.rstrip("\r\n"))
        if m and m.group(2) == file_id:
            if m.group(3):
                raise PatchUnsupported("the component is a stripped prefab stub; patch the prefab")
            start = i + 1
            continue
        if start >= 0 and line.startswith("--- "):
            return start, i
    if start < 0:
        raise PatchInvalid(f"document &{file_id} not found in the file")
    return start, len(lines)


def _indent(line: str) -> int:
    return len(line) - len(line.lstrip(" "))


def _field_line(lines: list[str], start: int, end: int, key: str) -> int:
    for i in range(start, end):
        if lines[i].startswith(f"  {key}:") and _indent(lines[i]) == 2:
            return i
    keys = [ln.split(":")[0].strip() for ln in lines[start:end] if _indent(ln) == 2 and ":" in ln]
    shown = ", ".join(k for k in keys if not k.startswith("m_"))[:300]
    raise PatchInvalid(f"field {key!r} not found in the component (fields: {shown or '-'})")


def _component(conn: sqlite3.Connection, target: sqlite3.Row, name: str | None) -> sqlite3.Row:
    if target["kind"] == "component":
        return target
    if target["kind"] != "scene_node":
        raise PatchUnsupported(f"cannot patch a {target['kind']} node; target a scene object")
    if _attrs(target).get("prefab_instance"):
        raise PatchUnsupported("prefab instance overrides are not patched; patch the prefab asset")
    rows = conn.execute(
        "SELECT n.* FROM edges e JOIN nodes n ON n.id=e.dst_id "
        "WHERE e.src_id=? AND e.rel='ATTACHES' AND n.kind='component'",
        (target["id"],),
    ).fetchall()
    if not name:
        raise PatchInvalid("set_prop on a scene object needs 'component'")
    hits = [r for r in rows if _attrs(r).get("type") == name or r["name"] == name]
    if len(hits) != 1:
        names = ", ".join(sorted({str(_attrs(r).get("type", r["name"])) for r in rows}))
        what = "no" if not hits else "several"
        raise PatchInvalid(f"{what} component {name!r} on {target['name']} (has: {names})")
    return hits[0]


def _set_prop(lines: list[str], comp: sqlite3.Row, op: Operation, nl: str) -> str:
    fid = str(_attrs(comp).get("fileID", ""))
    start, end = _doc_range(lines, fid)
    i = _field_line(lines, start, end, str(op.args["key"]))
    nxt = lines[i + 1] if i + 1 < end else ""
    if nxt.strip() and (_indent(nxt) > 2 or nxt.startswith("  - ")):
        raise PatchUnsupported(
            f"{op.args['key']} is a nested block; only one-line values are patched"
        )
    value = yaml_value(op.args["value"])
    old = lines[i].rstrip("\r\n")
    ending = lines[i][len(lines[i].rstrip("\r\n")) :] or nl  # keep this line's ending
    lines[i] = f"  {op.args['key']}: {value}{ending}"
    return f"{comp['name']}: {old.strip()} -> {lines[i].strip()}"


def _bind_event(
    conn: sqlite3.Connection, lines: list[str], comp: sqlite3.Row, op: Operation, nl: str
) -> str:
    if op.args.get("mode", "void") != "void":
        raise PatchUnsupported("bind_event supports mode 'void' (no argument) only")
    method = _row(conn, str(op.args["target_uri"]))
    ma = _attrs(method)
    if method["kind"] != "symbol" or ma.get("symbol_kind") != "method":
        raise PatchInvalid("bind_event target_uri must be a C# method")
    owner = str(ma.get("owner", ""))
    if op.args.get("target_component"):
        tcomp = _row(conn, str(op.args["target_component"]))
    else:
        cands = [
            r
            for r in conn.execute(
                "SELECT * FROM nodes WHERE kind='component' AND source_path=?",
                (comp["source_path"],),
            )
            if _attrs(r).get("type") == owner
        ]
        if len(cands) != 1:
            what = "no" if not cands else f"{len(cands)}"
            raise PatchInvalid(
                f"{what} {owner} components in {comp['source_path']}; give target_component"
            )
        tcomp = cands[0]
    if tcomp["source_path"] != comp["source_path"]:
        raise PatchUnsupported("the target component must be in the same scene or prefab")
    tfid = str(_attrs(tcomp).get("fileID", ""))
    ns = str(ma.get("namespace", "") or "")
    type_name = f"{ns}.{owner}" if ns else owner
    fid = str(_attrs(comp).get("fileID", ""))
    start, end = _doc_range(lines, fid)
    src = str(op.args["source"])
    i = _field_line(lines, start, end, src)
    field_end = next(
        (j for j in range(i + 1, end) if lines[j].strip() and _indent(lines[j]) <= 2), end
    )
    calls = next(
        (j for j in range(i + 1, field_end) if lines[j].strip().startswith("m_Calls:")), -1
    )
    if calls < 0 or _indent(lines[calls]) != 6:
        raise PatchInvalid(f"{src} is not a UnityEvent field (no m_PersistentCalls.m_Calls)")
    block_end = calls + 1
    while block_end < end and (
        _indent(lines[block_end]) > 6 or lines[block_end].startswith("      - ")
    ):
        block_end += 1
    existing = "".join(lines[calls + 1 : block_end])
    if (
        f"m_Target: {{fileID: {tfid}}}" in existing
        and f"m_MethodName: {method['name']}" in existing
    ):
        for k in range(calls + 1, block_end):
            if lines[k].strip() == f"- m_Target: {{fileID: {tfid}}}":
                for j in range(k + 1, min(k + 4, block_end)):
                    if lines[j].strip() == f"m_MethodName: {method['name']}":
                        raise PatchInvalid(f"{src} already calls {owner}.{method['name']}")
    entry = CALL_TEMPLATE.format(fid=tfid, type_name=type_name, method=method["name"])
    new = [" " * 6 + ln + nl for ln in entry.split("\n")]
    if lines[calls].rstrip("\r\n").endswith("[]"):
        lines[calls] = " " * 6 + "m_Calls:" + nl
    lines[block_end:block_end] = new
    return f"{comp['name']}.{src} += {owner}.{method['name']} (target &{tfid})"


def plan(root: Any, req: PlanRequest) -> PatchPlan:
    conn, spec = req.conn, req.spec
    target = _row(conn, spec.target_uri)
    rel = str(target["source_path"])
    if not rel.endswith((".unity", ".prefab", ".asset")):
        raise PatchUnsupported(f"{rel}: only scenes, prefabs and assets are patched")
    raw = safe_path(root, rel).read_bytes()
    bom = raw.startswith(b"\xef\xbb\xbf")
    text, ok = read_text(safe_path(root, rel))
    if not ok:
        raise PatchUnsupported(f"{rel} is not UTF-8 text (binary serialization?)")
    nl = "\r\n" if text.count("\r\n") * 2 > text.count("\n") else "\n"  # the majority
    lines = text.splitlines(keepends=True)
    out = PatchPlan(rel)
    for op in spec.operations:
        if op.op == "set_prop":
            comp = _component(conn, target, op.args.get("component"))
            out.notes.append(_set_prop(lines, comp, op, nl))
        elif op.op == "bind_event":
            comp = (
                _component(conn, target, op.args.get("component") or None)
                if (target["kind"] == "component" or op.args.get("component"))
                else _event_owner(conn, target, str(op.args["source"]))
            )
            out.notes.append(_bind_event(conn, lines, comp, op, nl))
        else:
            raise PatchUnsupported(f"{op.op} is not a Unity operation (set_prop, bind_event)")
    new = "".join(lines)
    out.edits.append(
        FileEdit(rel, ("\ufeff" if bom else "") + text, ("\ufeff" if bom else "") + new)
    )
    return out


def _event_owner(conn: sqlite3.Connection, target: sqlite3.Row, source: str) -> sqlite3.Row:
    """The one component of ``target`` whose YAML has the event field ``source``."""
    if target["kind"] != "scene_node":
        raise PatchUnsupported(f"cannot patch a {target['kind']} node")
    rows = conn.execute(
        "SELECT n.* FROM edges e JOIN nodes n ON n.id=e.dst_id "
        "WHERE e.src_id=? AND e.rel='ATTACHES' AND n.kind='component'",
        (target["id"],),
    ).fetchall()
    hits = [
        r
        for r in rows
        if conn.execute(
            "SELECT 1 FROM edges WHERE src_id=? AND rel='BINDS_EVENT' AND evidence LIKE ?",
            (r["id"], source + "%"),
        ).fetchone()
    ]
    if len(hits) == 1:
        return hits[0]
    mbs = [r for r in rows if _attrs(r).get("class_id") == 114]
    if len(mbs) == 1:
        return mbs[0]
    raise PatchInvalid(f"say which component of {target['name']} has {source} ('component')")


def check(edit: FileEdit) -> str | None:
    """Syntax check of a patched YAML file: same documents, still parseable."""
    from eic.adapters.unity.yaml_doc import parse_documents

    def headers(t: str) -> list[str]:
        return [ln for ln in t.splitlines() if ln.startswith("--- !u!")]

    if edit.old is not None and headers(edit.old) != headers(edit.new):
        return "the YAML document list changed"
    try:
        parse_documents(edit.new)
    except Exception as e:  # noqa: BLE001 - any parser failure means the edit is bad
        return f"YAML no longer parses: {e}"
    return None
