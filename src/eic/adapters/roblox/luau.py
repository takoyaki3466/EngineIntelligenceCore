"""Luau via tree-sitter-luau: functions, calls, ``require`` and RemoteEvent wiring.

Instance expressions (``script.Parent.X``, ``game.ReplicatedStorage.Y``,
``game:GetService("S").Z``, locals bound to them, ``:WaitForChild("N")``) are turned into
instance paths such as ``ReplicatedStorage/Shared/Util`` when they are static.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from functools import lru_cache

import tree_sitter as ts
import tree_sitter_luau as tl

EVENT_MEMBERS = {
    "OnServerEvent",
    "OnClientEvent",
    "OnServerInvoke",
    "OnClientInvoke",
    "Event",
    "OnInvoke",
}
FIRE_METHODS = {
    "FireServer",
    "FireClient",
    "FireAllClients",
    "InvokeServer",
    "InvokeClient",
    "Fire",
    "Invoke",
}
CHILD_METHODS = {"WaitForChild", "FindFirstChild"}


@lru_cache(maxsize=1)
def parser() -> ts.Parser:
    """A shared Luau parser."""
    return ts.Parser(ts.Language(tl.language()))


@dataclass
class InstRef:
    """A reference to an instance: a path when static, else the last literal child name."""

    path: str | None  # e.g. "ReplicatedStorage/Remotes/DamageEvent"
    dynamic: str | None = None  # name from WaitForChild("...") when the base is unknown
    via_string: bool = False  # some segment came from a string argument


@dataclass
class LuauCall:
    """A call inside a function (or the chunk)."""

    name: str
    receiver: str | None
    line: int


@dataclass
class Require:
    """``require(...)``."""

    ref: InstRef
    line: int
    text: str


@dataclass
class Wire:
    """A RemoteEvent/BindableEvent use: ``listen`` (``:Connect``) or ``fire``."""

    ref: InstRef
    mode: str
    member: str
    handler: str | None
    line: int
    text: str


@dataclass
class LuauFunc:
    """A function declaration."""

    name: str
    qualname: str
    owner: str
    line_start: int
    line_end: int
    signature: str
    hash: str
    calls: list[LuauCall] = field(default_factory=list)
    wires: list[Wire] = field(default_factory=list)
    requires: list[Require] = field(default_factory=list)


@dataclass
class LuauFile:
    """Everything extracted from one script."""

    funcs: list[LuauFunc] = field(default_factory=list)
    top: LuauFunc | None = None  # code outside functions
    has_errors: bool = False


def _t(n: ts.Node | None) -> str:
    return n.text.decode("utf-8", "replace") if n is not None and n.text is not None else ""


class _Ctx:
    def __init__(self, script_path: str) -> None:
        self.script = [p for p in script_path.split("/") if p]
        self.alias: dict[str, InstRef] = {}

    def ref(self, n: ts.Node | None) -> InstRef | None:
        """Instance path of an expression, or None when it is not an instance expression."""
        if n is None:
            return None
        if n.type == "identifier":
            name = _t(n)
            if name == "script":
                return InstRef("/".join(self.script))
            if name == "game":
                return InstRef("")
            if name == "workspace":
                return InstRef("Workspace")
            return self.alias.get(name)
        if n.type == "parenthesized_expression" and n.named_children:
            return self.ref(n.named_children[0])
        if n.type == "dot_index_expression":
            base = self.ref(n.child_by_field_name("table") or n.named_children[0])
            field_n = n.child_by_field_name("field") or n.named_children[-1]
            return _child(base, _t(field_n))
        if n.type == "function_call":
            callee = n.child_by_field_name("name") or n.named_children[0]
            if callee.type != "method_index_expression":
                return None
            obj = callee.named_children[0]
            method = _t(callee.named_children[-1])
            arg = _first_string(n)
            if method == "GetService" and arg and _t(obj) == "game":
                return InstRef(arg)
            if method in CHILD_METHODS and arg:
                base = self.ref(obj)
                if base is None or base.path is None:
                    return InstRef(None, arg, True)
                r = _child(base, arg)
                if r is not None:
                    r.via_string = True
                return r
        return None


def _child(base: InstRef | None, name: str) -> InstRef | None:
    if base is None:
        return None
    if base.path is None:
        return InstRef(None, name, True)
    if name == "Parent":
        parts = base.path.split("/") if base.path else []
        return InstRef("/".join(parts[:-1]), via_string=base.via_string)
    return InstRef(f"{base.path}/{name}" if base.path else name, via_string=base.via_string)


def _first_string(call: ts.Node) -> str | None:
    args = call.child_by_field_name("arguments") or next(
        (c for c in call.named_children if c.type == "arguments"), None
    )
    if args is None or not args.named_children:
        return None
    a = args.named_children[0]
    if a.type == "string":
        content = next((c for c in a.named_children if c.type == "string_content"), None)
        return _t(content) if content is not None else _t(a).strip("\"'`")
    return None


def _args(call: ts.Node) -> list[ts.Node]:
    args = next((c for c in call.named_children if c.type == "arguments"), None)
    return list(args.named_children) if args is not None else []


def _func_name(n: ts.Node) -> tuple[str, str, str]:
    """(name, qualname, owner) of a function_declaration."""
    name_n = n.child_by_field_name("name") or next(
        (
            c
            for c in n.named_children
            if c.type in ("identifier", "dot_index_expression", "method_index_expression")
        ),
        None,
    )
    q = _t(name_n).replace(":", ".")
    if "." in q:
        owner, _, name = q.rpartition(".")
        return name, q, owner
    return q, q, ""


def _walk(node: ts.Node, ctx: _Ctx, fn: LuauFunc, out: LuauFile, stem: str) -> None:
    for c in node.named_children:
        if c.type in ("function_declaration", "local_function_declaration") or (
            c.type == "function_declaration"
        ):
            _decl(c, ctx, out, stem)
            continue
        if c.type == "variable_declaration" or c.type == "assignment_statement":
            _bind(c, ctx)
        if c.type == "function_call":
            _call(c, ctx, fn)
        _walk(c, ctx, fn, out, stem)


def _bind(n: ts.Node, ctx: _Ctx) -> None:
    assign = (
        n
        if n.type == "assignment_statement"
        else next((c for c in n.named_children if c.type == "assignment_statement"), None)
    )
    if assign is None:
        return
    names = next((c for c in assign.named_children if c.type == "variable_list"), None)
    values = next((c for c in assign.named_children if c.type == "expression_list"), None)
    if names is None or values is None:
        return
    for var, val in zip(names.named_children, values.named_children, strict=False):
        if var.type != "identifier":
            continue
        r = ctx.ref(val)
        if r is not None:
            ctx.alias[_t(var)] = r


def _call(c: ts.Node, ctx: _Ctx, fn: LuauFunc) -> None:
    callee = c.child_by_field_name("name") or c.named_children[0]
    line = c.start_point[0] + 1
    text = _t(c).splitlines()[0][:120]
    if callee.type == "identifier":
        name = _t(callee)
        if name == "require":
            args = _args(c)
            r = ctx.ref(args[0]) if args else None
            fn.requires.append(Require(r or InstRef(None), line, text))
            return
        fn.calls.append(LuauCall(name, "", line))
        return
    if callee.type == "dot_index_expression":
        recv = callee.named_children[0]
        name = _t(callee.named_children[-1])
        fn.calls.append(LuauCall(name, _t(recv), line))
        return
    if callee.type == "method_index_expression":
        obj = callee.named_children[0]
        method = _t(callee.named_children[-1])
        if method == "Connect" and obj.type == "dot_index_expression":
            member = _t(obj.named_children[-1])
            if member in EVENT_MEMBERS:
                r = ctx.ref(obj.named_children[0])
                args = _args(c)
                handler = _t(args[0]) if args and args[0].type == "identifier" else None
                if r is not None:
                    fn.wires.append(Wire(r, "listen", member, handler, line, text))
                return
        if method in FIRE_METHODS:
            r = ctx.ref(obj)
            if r is not None:
                fn.wires.append(Wire(r, "fire", method, None, line, text))
                return
        if method in CHILD_METHODS or method == "GetService":
            return
        fn.calls.append(LuauCall(method, _t(obj), line))


def _decl(n: ts.Node, ctx: _Ctx, out: LuauFile, stem: str) -> None:
    name, qual, owner = _func_name(n)
    if not name:
        return
    body = n.text or b""
    params = next((c for c in n.named_children if c.type == "parameters"), None)
    fn = LuauFunc(
        name,
        qual,
        owner or stem,
        n.start_point[0] + 1,
        n.end_point[0] + 1,
        f"function {qual}{_t(params) if params is not None else '()'}",
        hashlib.sha256(body).hexdigest(),
    )
    out.funcs.append(fn)
    block = next((c for c in n.named_children if c.type == "block"), None)
    if block is not None:
        _walk(block, ctx, fn, out, stem)


def parse_luau(source: bytes, script_path: str, stem: str) -> LuauFile:
    """Parse one script; ``script_path`` is its instance path (``A/B/Script``)."""
    tree = parser().parse(source)
    out = LuauFile(has_errors=tree.root_node.has_error)
    ctx = _Ctx(script_path)
    top = LuauFunc("<top>", "<top>", stem, 1, tree.root_node.end_point[0] + 1, "", "")
    _walk(tree.root_node, ctx, top, out, stem)
    out.top = top
    return out


def syntax_ok(source: bytes) -> bool:
    """True when tree-sitter-luau finds no syntax error (used to check the Studio plugin)."""
    return not parser().parse(source).root_node.has_error
