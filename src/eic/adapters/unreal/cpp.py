"""Unreal C++ through tree-sitter-cpp. UE reflection macros (``UCLASS(...)``,
``UFUNCTION(...)``, ``GENERATED_BODY()``, ``MYGAME_API`` …) are blanked out first, keeping
byte offsets and line numbers, and recorded so each declaration knows its macro.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

import tree_sitter as ts
import tree_sitter_cpp as tcpp

from eic.adapters.base import sha256_text

REFLECT = ("UCLASS", "USTRUCT", "UENUM", "UINTERFACE", "UFUNCTION", "UPROPERTY", "UDELEGATE")
BLANK_CALLS = REFLECT + (
    "UPARAM",
    "UMETA",
    "GENERATED_BODY",
    "GENERATED_UCLASS_BODY",
    "GENERATED_USTRUCT_BODY",
    "GENERATED_IINTERFACE_BODY",
    "GENERATED_UINTERFACE_BODY",
)
_MACRO = re.compile(
    r"\b(" + "|".join(BLANK_CALLS) + r"|DECLARE_[A-Z_]*DELEGATE[A-Za-z_]*|DECLARE_EVENT[A-Za-z_]*)"
    r"\s*\("
)
_API = re.compile(rb"\b[A-Z][A-Z0-9_]*_API\b")
ASSET_PATH = re.compile(r"^/(?:Game|Engine|Script|[A-Z][A-Za-z0-9_]*)/[^\s\"']+$")
MAX_MACRO_ARGS = 4000
TYPE_KINDS = {"class_specifier": "class", "struct_specifier": "struct", "enum_specifier": "enum"}


def parser() -> ts.Parser:
    return ts.Parser(ts.Language(tcpp.language()))


@dataclass
class Macro:
    name: str
    args: str
    start: int
    end: int
    line: int


@dataclass
class CppCall:
    name: str
    receiver: str | None
    line: int


@dataclass
class AssetRef:
    path: str  # game path without the object suffix: /Game/Meshes/SM_Rock
    api: str
    line: int
    text: str


@dataclass
class CppSymbol:
    """A type, a method (declaration or definition), a reflected field or a delegate type."""

    kind: str  # class | struct | enum | method | field | delegate
    name: str
    owner: str
    line_start: int
    line_end: int
    signature: str
    hash: str
    reflected: str = ""  # UCLASS / UFUNCTION / UPROPERTY …
    specifiers: str = ""
    bases: list[str] = field(default_factory=list)
    definition: bool = False
    calls: list[CppCall] = field(default_factory=list)
    assets: list[AssetRef] = field(default_factory=list)

    @property
    def qualname(self) -> str:
        return f"{self.owner}.{self.name}" if self.owner else self.name


@dataclass
class CppFile:
    symbols: list[CppSymbol] = field(default_factory=list)
    includes: list[tuple[str, int]] = field(default_factory=list)
    has_errors: bool = False


def blank_macros(src: bytes) -> tuple[bytes, list[Macro]]:
    """Replace reflection macros (with balanced arguments) and ``*_API`` by spaces."""
    text = src.decode("utf-8", "replace")
    out = bytearray(text.encode("utf-8"))  # offsets below are of this re-encoded text
    macros: list[Macro] = []
    pos_c, pos_b = 0, 0  # running char -> byte offset (linear, not per macro)

    def byte_at(c: int) -> int:
        nonlocal pos_c, pos_b
        pos_b += len(text[pos_c:c].encode("utf-8"))
        pos_c = c
        return pos_b

    for m in _MACRO.finditer(text):
        line_start = text.rfind("\n", 0, m.start()) + 1
        if "//" in text[line_start : m.start()] or m.start() < pos_c:
            continue  # in a line comment, or inside a macro already blanked
        depth, i, quote = 0, m.end() - 1, ""
        limit = min(len(text), m.end() + MAX_MACRO_ARGS)
        while i < limit:
            ch = text[i]
            if quote:
                if ch == "\\":
                    i += 1
                elif ch == quote:
                    quote = ""
            elif ch in "\"'":
                quote = ch
            elif ch == "(":
                depth += 1
            elif ch == ")":
                depth -= 1
                if depth == 0:
                    break
            i += 1
        if i >= limit:
            continue  # unbalanced: leave it to the parser rather than blank to the end
        b0 = byte_at(m.start())
        b1 = byte_at(i + 1)
        args = text[m.end() : i]
        macros.append(
            Macro(m.group(1), " ".join(args.split()), b0, b1, text.count("\n", 0, m.start()) + 1)
        )
        for k in range(b0, min(b1, len(out))):
            if out[k] not in (10, 13):
                out[k] = 32
    for am in _API.finditer(bytes(out)):
        for k in range(am.start(), am.end()):
            out[k] = 32
    return bytes(out), macros


def _t(n: ts.Node | None) -> str:
    return n.text.decode("utf-8", "replace") if n is not None and n.text is not None else ""


def _one_line(s: str, cap: int = 200) -> str:
    s = " ".join(s.split())
    return s if len(s) <= cap else s[: cap - 1] + "…"


def asset_path(raw: str) -> str | None:
    """``/Game/BP/BP_X.BP_X_C`` -> ``/Game/BP/BP_X``; None when not an object path."""
    if not ASSET_PATH.match(raw):
        return None
    head, _, _obj = raw.partition(".")
    head = head.split(":", 1)[0]
    return head.rstrip("/") or None


class _Parse:
    def __init__(self, src: bytes, macros: list[Macro]) -> None:
        self.src = src
        self.macros = sorted(macros, key=lambda m: m.start)
        self.out = CppFile()
        self.delegates = [m for m in self.macros if m.name.startswith("DECLARE_")]

    def macro_before(self, start: int, floor: int, names: tuple[str, ...]) -> Macro | None:
        best = None
        for m in self.macros:
            if m.end > start:
                break
            if m.start >= floor and m.name in names:
                best = m
        return best

    # --- body scan ------------------------------------------------------------------
    def body(self, node: ts.Node, sym: CppSymbol) -> None:
        stack = [node]
        while stack:
            n = stack.pop()
            if n.type == "call_expression":
                self.call(n, sym)
            elif n.type == "string_literal":
                raw = "".join(_t(c) for c in n.children if c.type == "string_content")
                path = asset_path(raw)
                if path:
                    api = self.enclosing_api(n)
                    line = n.start_point[0] + 1
                    stmt = n
                    while stmt.parent is not None and not stmt.type.endswith(
                        ("statement", "declaration")
                    ):
                        stmt = stmt.parent
                    sym.assets.append(AssetRef(path, api, line, _one_line(_t(stmt), 160)))
            stack.extend(reversed(n.children))

    @staticmethod
    def enclosing_api(n: ts.Node) -> str:
        p = n.parent
        hops = 0
        while p is not None and hops < 8:
            if p.type == "call_expression":
                name = _callee(p.child_by_field_name("function"))[0]
                if name not in ("TEXT", "FString", "FName", "FText"):
                    return name
            if p.type in ("init_declarator", "declaration"):
                t = p.child_by_field_name("type")
                if t is not None:
                    return _one_line(_t(t), 60)
            p = p.parent
            hops += 1
        return ""

    def call(self, n: ts.Node, sym: CppSymbol) -> None:
        name, receiver = _callee(n.child_by_field_name("function"))
        if name and name not in ("TEXT", "check", "ensure", "verify", "UE_LOG"):
            sym.calls.append(CppCall(name, receiver, n.start_point[0] + 1))

    # --- declarations ---------------------------------------------------------------
    def walk(self, node: ts.Node, owner: str = "", floor: int = 0) -> None:
        prev_end = floor
        for n in node.children:
            t = n.type
            if t in ("namespace_definition", "linkage_specification"):
                body = n.child_by_field_name("body")
                if body is not None:
                    self.walk(body, owner, n.start_byte)
            elif t in TYPE_KINDS and n.child_by_field_name("body") is not None:
                self.type_spec(n, owner, prev_end)
            elif t in ("declaration", "field_declaration", "type_definition"):
                spec = n.child_by_field_name("type")
                if (
                    spec is not None
                    and spec.type in TYPE_KINDS
                    and spec.child_by_field_name("body")
                ):
                    self.type_spec(spec, owner, prev_end)
                elif owner and t in ("field_declaration", "declaration"):
                    self.member(n, owner, prev_end)
            elif t == "function_definition":
                self.function(n, owner, prev_end)
            elif t == "template_declaration":
                self.walk(n, owner, prev_end)
            elif t == "preproc_include":
                path = n.child_by_field_name("path")
                if path is not None and path.type == "string_literal":
                    self.out.includes.append((_t(path).strip('"'), n.start_point[0] + 1))
            elif t.startswith("preproc_"):
                self.walk(n, owner, prev_end)
            if t not in ("comment",):
                prev_end = n.end_byte

    def type_spec(self, n: ts.Node, owner: str, floor: int) -> None:
        name = _t(n.child_by_field_name("name")).split("::")[-1]
        if not name:
            return
        m = self.macro_before(n.start_byte, floor, ("UCLASS", "USTRUCT", "UENUM", "UINTERFACE"))
        bases: list[str] = []
        for c in n.children:
            if c.type == "base_class_clause":
                for b in c.named_children:
                    if b.type in ("type_identifier", "qualified_identifier", "template_type"):
                        bases.append(_t(b).split("<")[0].split("::")[-1])
        body = n.child_by_field_name("body")
        head = self.src[n.start_byte : body.start_byte if body else n.end_byte].decode(
            "utf-8", "replace"
        )
        sym = CppSymbol(
            TYPE_KINDS[n.type],
            name,
            owner,
            n.start_point[0] + 1,
            n.end_point[0] + 1,
            _one_line(head),
            sha256_text(_t(n)),
            m.name if m else "",
            m.args if m else "",
            bases,
        )
        self.out.symbols.append(sym)
        if body is not None and n.type != "enum_specifier":
            self.walk(body, name, body.start_byte)

    def member(self, n: ts.Node, owner: str, floor: int) -> None:
        decl = n.child_by_field_name("declarator")
        fn = _find(decl, "function_declarator")
        if fn is not None:
            name = _decl_name(fn.child_by_field_name("declarator"))
            m = self.macro_before(n.start_byte, floor, ("UFUNCTION",))
            kind = "method"
        else:
            name = _decl_name(decl)
            m = self.macro_before(n.start_byte, floor, ("UPROPERTY",))
            if m is None:
                return  # only reflected fields: plain members stay out of the graph
            kind = "field"
        if not name:
            return
        self.out.symbols.append(
            CppSymbol(
                kind,
                name,
                owner,
                n.start_point[0] + 1,
                n.end_point[0] + 1,
                _one_line(_t(n).rstrip(";")),
                sha256_text(_t(n)),
                m.name if m else "",
                m.args if m else "",
            )
        )

    def function(self, n: ts.Node, owner: str, floor: int) -> None:
        decl = _find(n.child_by_field_name("declarator"), "function_declarator")
        if decl is None:
            return
        target = decl.child_by_field_name("declarator")
        full = _t(target)
        name = _decl_name(target)
        cls = owner
        if target is not None and target.type == "qualified_identifier":
            scope = full.rsplit("::", 1)[0]
            cls = scope.split("::")[-1].split("<")[0]
        m = self.macro_before(n.start_byte, floor, ("UFUNCTION",)) if owner else None
        body = n.child_by_field_name("body")
        head = self.src[n.start_byte : body.start_byte if body else n.end_byte].decode(
            "utf-8", "replace"
        )
        sym = CppSymbol(
            "method",
            name,
            cls,
            n.start_point[0] + 1,
            n.end_point[0] + 1,
            _one_line(head),
            sha256_text(_t(n)),
            m.name if m else "",
            m.args if m else "",
            definition=True,
        )
        if body is not None:
            self.body(body, sym)
        self.out.symbols.append(sym)


def _find(n: ts.Node | None, typ: str) -> ts.Node | None:
    while n is not None:
        if n.type == typ:
            return n
        n = n.child_by_field_name("declarator")
    return None


def _decl_name(n: ts.Node | None) -> str:
    while n is not None and n.type in (
        "pointer_declarator",
        "reference_declarator",
        "init_declarator",
        "array_declarator",
        "function_declarator",
        "bitfield_clause",
    ):
        n = n.child_by_field_name("declarator")
    text = _t(n)
    return text.split("::")[-1].lstrip("~*&") if n is not None else ""


def _callee(f: ts.Node | None) -> tuple[str, str | None]:
    if f is None:
        return "", None
    if f.type == "identifier":
        return _t(f), None
    if f.type == "field_expression":
        return _t(f.child_by_field_name("field")).split("<")[0], _one_line(
            _t(f.child_by_field_name("argument")), 60
        )
    if f.type == "qualified_identifier":
        text = _t(f)
        scope, _, name = text.rpartition("::")
        return name.split("<")[0], scope
    if f.type == "template_function":
        return _t(f.child_by_field_name("name")).split("::")[-1], None
    return "", None


def parse_cpp(source: bytes) -> CppFile:
    """Types, reflected members, method definitions with calls and asset paths, includes."""
    blanked, macros = blank_macros(source)
    tree = parser().parse(blanked)
    p = _Parse(blanked, macros)
    p.out.has_errors = tree.root_node.has_error
    p.walk(tree.root_node)
    for m in p.delegates:  # DECLARE_DYNAMIC_MULTICAST_DELEGATE_OneParam(FOnDied, ...)
        name = m.args.split(",")[0].strip()
        if name:
            p.out.symbols.append(
                CppSymbol(
                    "delegate",
                    name,
                    "",
                    m.line,
                    m.line,
                    f"{m.name}({m.args})"[:200],
                    sha256_text(m.args),
                    m.name,
                )  # fmt: skip
            )
    return p.out
