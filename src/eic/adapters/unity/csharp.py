"""C# extraction with tree-sitter: types, methods, inheritance, calls and string references."""

from __future__ import annotations

import re
from dataclasses import dataclass, field

import tree_sitter as ts
import tree_sitter_c_sharp as tscs

from eic.adapters.base import sha256_bytes
from eic.graph.resolve import METHOD_APIS, OBJECT_APIS, TYPE_APIS

TYPE_NODES = {
    "class_declaration": "class",
    "struct_declaration": "struct",
    "interface_declaration": "interface",
    "enum_declaration": "enum",
    "record_declaration": "record",
}
METHOD_NODES = {"method_declaration", "constructor_declaration"}
DYNAMIC_APIS = METHOD_APIS | TYPE_APIS | OBJECT_APIS
GENERIC_FACTORIES = {
    "GetComponent",
    "AddComponent",
    "FindObjectOfType",
    "FindFirstObjectByType",
    "FindAnyObjectByType",
    "GetComponentInChildren",
    "GetComponentInParent",
}

_PARSER: ts.Parser | None = None


def parser() -> ts.Parser:
    """A shared C# parser."""
    global _PARSER
    if _PARSER is None:
        _PARSER = ts.Parser(ts.Language(tscs.language()))
    return _PARSER


@dataclass
class Call:
    """A method call inside a method body."""

    name: str
    receiver: str | None
    on_type: str | None
    line: int


@dataclass
class DynamicRef:
    """A string-based reference such as ``SendMessage("OnDeath")``."""

    api: str
    name: str
    line: int


@dataclass
class CsMethod:
    """A method or constructor."""

    name: str
    signature: str
    line_start: int
    line_end: int
    hash: str
    calls: list[Call] = field(default_factory=list)
    dynamic: list[DynamicRef] = field(default_factory=list)


@dataclass
class CsType:
    """A class, struct, interface, enum or record."""

    name: str
    qualname: str
    kind: str
    namespace: str
    bases: list[str]
    fields: dict[str, str]
    line_start: int
    line_end: int
    hash: str
    methods: list[CsMethod] = field(default_factory=list)


@dataclass
class CsFile:
    """Everything extracted from one ``.cs`` file."""

    types: list[CsType]
    has_errors: bool


def _text(n: ts.Node | None) -> str:
    return n.text.decode("utf-8", "replace") if n is not None and n.text is not None else ""


def type_name(n: ts.Node | None) -> str | None:
    """Simple name of a type node (``List<X>`` -> ``List``, ``A.B`` -> ``B``)."""
    if n is None:
        return None
    t = n.type
    if t == "identifier":
        return _text(n)
    if t == "generic_name":
        return _text(n.named_children[0]) if n.named_children else None
    if t in ("qualified_name", "alias_qualified_name"):
        return type_name(n.named_children[-1]) if n.named_children else None
    if t == "nullable_type":
        return type_name(n.named_children[0]) if n.named_children else None
    if t == "predefined_type":
        return _text(n)
    if t == "array_type":
        return "Array"
    if t == "implicit_type":
        return None
    return None


def _string_value(n: ts.Node) -> str | None:
    if n.type in ("string_literal", "verbatim_string_literal", "raw_string_literal"):
        s = _text(n)
        return re.sub(r'^@?"+|"+$', "", s)
    if n.type == "invocation_expression":
        fn = n.child_by_field_name("function")
        if fn is not None and _text(fn) == "nameof":
            args = n.child_by_field_name("arguments")
            if args is not None and args.named_children:
                return _text(args.named_children[0]).rsplit(".", 1)[-1]
    return None


def _first_arg(inv: ts.Node) -> ts.Node | None:
    args = inv.child_by_field_name("arguments")
    if args is None or not args.named_children:
        return None
    a = args.named_children[0]
    return a.named_children[0] if a.type == "argument" and a.named_children else a


def _scope_types(method: ts.Node) -> dict[str, str]:
    """Declared types of parameters and locals (``var x = new T()`` and ``GetComponent<T>()``)."""
    out: dict[str, str] = {}
    params = method.child_by_field_name("parameters")
    if params is not None:
        for p in params.named_children:
            if p.type == "parameter":
                tn = type_name(p.child_by_field_name("type"))
                nm = p.child_by_field_name("name")
                if tn and nm is not None:
                    out[_text(nm)] = tn
    stack = [method]
    while stack:
        n = stack.pop()
        if n.type == "variable_declaration":
            tn = type_name(n.child_by_field_name("type"))
            for d in n.named_children:
                if d.type != "variable_declarator":
                    continue
                name_node = d.child_by_field_name("name") or (
                    d.named_children[0] if d.named_children else None
                )
                if name_node is None:
                    continue
                inferred = tn or _infer(d)
                if inferred:
                    out[_text(name_node)] = inferred
        stack.extend(n.named_children)
    return out


def _infer(declarator: ts.Node) -> str | None:
    for c in declarator.named_children:
        if c.type == "object_creation_expression":
            return type_name(c.child_by_field_name("type"))
        if c.type == "invocation_expression":
            fn = c.child_by_field_name("function")
            if fn is not None and fn.type == "member_access_expression":
                fn = fn.child_by_field_name("name")
            if (
                fn is not None
                and fn.type == "generic_name"
                and fn.named_children
                and _text(fn.named_children[0]) in GENERIC_FACTORIES
            ):
                targs = fn.named_children[-1]
                if targs.named_children:
                    return type_name(targs.named_children[0])
    return None


def _receiver_type(
    recv: ts.Node, scope: dict[str, str], fields: dict[str, str], owner: str
) -> str | None:
    if _text(recv) in ("this", "base"):
        return owner
    if recv.type == "member_access_expression":
        e = recv.child_by_field_name("expression")
        nm = recv.child_by_field_name("name")
        if e is not None and _text(e) == "this" and nm is not None:
            return fields.get(_text(nm))
        return None
    if recv.type == "identifier":
        name = _text(recv)
        if name in scope:
            return scope[name]
        if name in fields:
            return fields[name]
        if name[:1].isupper():
            return name  # static call on a type
    return None


def _method(n: ts.Node, owner: str, fields: dict[str, str]) -> CsMethod:
    name_node = n.child_by_field_name("name")
    body = n.child_by_field_name("body")
    end = body.start_byte if body is not None else n.end_byte
    src = n.text or b""
    sig = " ".join(src[: end - n.start_byte].decode("utf-8", "replace").split())
    m = CsMethod(
        _text(name_node), sig, n.start_point.row + 1, n.end_point.row + 1, sha256_bytes(src)
    )
    if body is None:
        return m
    scope = _scope_types(n)
    stack = [body]
    found: list[ts.Node] = []
    while stack:
        x = stack.pop()
        if x.type == "invocation_expression":
            found.append(x)
        stack.extend(x.named_children)
    for inv in sorted(found, key=lambda x: x.start_byte):
        fn = inv.child_by_field_name("function")
        if fn is None:
            continue
        line = inv.start_point.row + 1
        recv: ts.Node | None = None
        if fn.type == "member_access_expression":
            recv = fn.child_by_field_name("expression")
            fn = fn.child_by_field_name("name")
            if fn is None:
                continue
        if fn.type == "generic_name":
            name = _text(fn.named_children[0]) if fn.named_children else ""
        elif fn.type == "identifier":
            name = _text(fn)
        else:
            continue
        if name == "nameof" or not name:
            continue
        if name in DYNAMIC_APIS and fn.type != "generic_name":
            arg = _first_arg(inv)
            value = _string_value(arg) if arg is not None else None
            if value:
                m.dynamic.append(DynamicRef(name, value, line))
                continue
        if recv is None:
            m.calls.append(Call(name, None, None, line))
        else:
            on_type = _receiver_type(recv, scope, fields, owner)
            m.calls.append(Call(name, _text(recv)[:60], on_type, line))
    return m


def _fields(body: ts.Node) -> dict[str, str]:
    out: dict[str, str] = {}
    for c in body.named_children:
        if c.type == "field_declaration":
            for vd in c.named_children:
                if vd.type == "variable_declaration":
                    tn = type_name(vd.child_by_field_name("type"))
                    for d in vd.named_children:
                        if d.type == "variable_declarator":
                            nm = d.child_by_field_name("name") or (
                                d.named_children[0] if d.named_children else None
                            )
                            if nm is not None and tn:
                                out[_text(nm)] = tn
        elif c.type == "property_declaration":
            tn = type_name(c.child_by_field_name("type"))
            nm = c.child_by_field_name("name")
            if tn and nm is not None:
                out[_text(nm)] = tn
    return out


def _bases(n: ts.Node) -> list[str]:
    for c in n.named_children:
        if c.type == "base_list":
            out = []
            for b in c.named_children:
                tn = (
                    type_name(b)
                    if b.type != "primary_constructor_base_type"
                    else type_name(b.named_children[0] if b.named_children else None)
                )
                if tn:
                    out.append(tn)
            return out
    return []


def parse_csharp(source: bytes) -> CsFile:
    """Parse one C# file."""
    tree = parser().parse(source)
    types: list[CsType] = []

    def visit(n: ts.Node, ns: str, outer: str) -> None:
        for c in n.named_children:
            if c.type in ("namespace_declaration", "file_scoped_namespace_declaration"):
                nm = _text(c.child_by_field_name("name"))
                inner_ns = f"{ns}.{nm}" if ns else nm
                if c.type == "file_scoped_namespace_declaration":
                    visit(c, inner_ns, outer)
                else:
                    body = c.child_by_field_name("body")
                    if body is not None:
                        visit(body, inner_ns, outer)
            elif c.type in TYPE_NODES:
                name = _text(c.child_by_field_name("name"))
                qual = f"{outer}.{name}" if outer else name
                body = c.child_by_field_name("body")
                fields = _fields(body) if body is not None else {}
                t = CsType(
                    name,
                    qual,
                    TYPE_NODES[c.type],
                    ns,
                    _bases(c),
                    fields,
                    c.start_point.row + 1,
                    c.end_point.row + 1,
                    sha256_bytes(c.text or b""),
                )
                types.append(t)
                if body is not None:
                    for m in body.named_children:
                        if m.type in METHOD_NODES:
                            t.methods.append(_method(m, name, fields))
                    visit(body, ns, qual)
            elif c.type == "declaration_list":
                visit(c, ns, outer)

    visit(tree.root_node, "", "")
    return CsFile(types, tree.root_node.has_error)
