"""A light parser for Unity's YAML subset (``--- !u!<classID> &<fileID>`` documents).

Values are kept as strings; flow maps ``{fileID: 1, guid: x}`` become dicts.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

HEADER = re.compile(r"^--- !u!(\d+) &(-?\d+)( stripped)?")
KEY = re.compile(r"^([^\s:{}\[\]'\"#-][^:{}\[\]]*?|-[^\s][^:]*?|'[^']*'|\"[^\"]*\"):(?:\s+(.*))?$")


@dataclass
class UnityDoc:
    """One object of a scene, prefab or asset file."""

    class_id: int
    file_id: str
    type_name: str
    body: dict[str, Any]
    stripped: bool
    line_start: int
    line_end: int
    text: str


def parse_documents(text: str) -> list[UnityDoc]:
    """Split ``text`` into Unity documents and parse each body."""
    lines = text.splitlines()
    starts = [i for i, ln in enumerate(lines) if ln.startswith("--- !u!")]
    docs: list[UnityDoc] = []
    for k, s in enumerate(starts):
        e = starts[k + 1] if k + 1 < len(starts) else len(lines)
        m = HEADER.match(lines[s])
        if not m:
            continue
        chunk = lines[s + 1 : e]
        parsed = parse_block_text(chunk)
        type_name, body = "", {}
        if isinstance(parsed, dict) and parsed:
            type_name = next(iter(parsed))
            inner = parsed[type_name]
            body = inner if isinstance(inner, dict) else {}
        docs.append(
            UnityDoc(
                int(m.group(1)),
                m.group(2),
                type_name,
                body,
                bool(m.group(3)),
                s + 1,
                e,
                "\n".join(lines[s:e]),
            )
        )
    return docs


def parse_block_text(lines: list[str]) -> Any:
    """Parse a block of YAML lines (mappings, ``- `` sequences, flow values)."""
    toks: list[list[Any]] = []
    for ln in lines:
        stripped = ln.strip()
        if not stripped or stripped.startswith("#") or stripped.startswith("%"):
            continue
        toks.append([len(ln) - len(ln.lstrip(" ")), stripped])
    if not toks:
        return {}
    value, _ = _block(toks, 0, toks[0][0])
    return value


def _is_seq(text: str) -> bool:
    return text == "-" or text.startswith("- ")


def _block(toks: list[list[Any]], i: int, indent: int) -> tuple[Any, int]:
    if _is_seq(toks[i][1]):
        return _seq(toks, i, indent)
    return _map(toks, i, indent)


def _map(toks: list[list[Any]], i: int, indent: int) -> tuple[dict[str, Any], int]:
    out: dict[str, Any] = {}
    last_key: str | None = None
    n = len(toks)
    while i < n:
        ind, text = toks[i]
        if ind < indent:
            break
        if ind > indent or (ind == indent and _is_seq(text)):
            if ind == indent:
                break
            # continuation of a multi-line scalar
            if last_key is not None and isinstance(out.get(last_key), str):
                out[last_key] = (out[last_key] + " " + _scalar(text)).strip()
            i += 1
            continue
        m = KEY.match(text)
        if not m:
            i += 1
            continue
        key = _unquote(m.group(1).strip())
        rest = (m.group(2) or "").strip()
        i += 1
        last_key = key
        if rest == "" or rest in ("|", ">", "|-", ">-"):
            if i < n and (toks[i][0] > indent or (toks[i][0] == indent and _is_seq(toks[i][1]))):
                out[key], i = _block(toks, i, toks[i][0])
            else:
                out[key] = ""
        else:
            out[key] = parse_inline(rest)
    return out, i


def _seq(toks: list[list[Any]], i: int, indent: int) -> tuple[list[Any], int]:
    out: list[Any] = []
    n = len(toks)
    while i < n and toks[i][0] == indent and _is_seq(toks[i][1]):
        text = toks[i][1]
        rest = text[1:].lstrip()
        if not rest:
            i += 1
            if i < n and toks[i][0] > indent:
                val, i = _block(toks, i, toks[i][0])
                out.append(val)
            else:
                out.append("")
            continue
        sub = indent + (len(text) - len(rest))
        if KEY.match(rest) and not rest.startswith(("{", "[")):
            toks[i] = [sub, rest]
            val, i = _map(toks, i, sub)
            out.append(val)
        else:
            out.append(parse_inline(rest))
            i += 1
    return out, i


def _unquote(s: str) -> str:
    if len(s) >= 2 and s[0] == s[-1] and s[0] in "'\"":
        inner = s[1:-1]
        return inner.replace("''", "'") if s[0] == "'" else inner.replace('\\"', '"')
    return s


def _scalar(s: str) -> str:
    return _unquote(s.strip())


def parse_inline(s: str) -> Any:
    """Parse a flow value: ``{a: b}``, ``[x, y]`` or a scalar."""
    s = s.strip()
    if s.startswith("{") or s.startswith("["):
        val, _ = _flow(s, 0)
        return val
    return _scalar(s)


def _flow(s: str, i: int) -> tuple[Any, int]:
    if s[i] == "{":
        out: dict[str, Any] = {}
        i += 1
        while i < len(s):
            while i < len(s) and s[i] in " ,":
                i += 1
            if i >= len(s) or s[i] == "}":
                return out, i + 1
            j = i
            while j < len(s) and s[j] not in ":}":
                j += 1
            key = s[i:j].strip()
            if j >= len(s) or s[j] == "}":
                out[key] = ""
                i = j
                continue
            i = j + 1
            while i < len(s) and s[i] == " ":
                i += 1
            val, i = _flow_value(s, i)
            out[key] = val
        return out, i
    lst: list[Any] = []
    i += 1
    while i < len(s):
        while i < len(s) and s[i] in " ,":
            i += 1
        if i >= len(s) or s[i] == "]":
            return lst, i + 1
        val, i = _flow_value(s, i)
        lst.append(val)
    return lst, i


def _flow_value(s: str, i: int) -> tuple[Any, int]:
    if i < len(s) and s[i] in "{[":
        return _flow(s, i)
    if i < len(s) and s[i] in "'\"":
        q = s[i]
        j = i + 1
        while j < len(s):
            if s[j] == q and not (q == "'" and j + 1 < len(s) and s[j + 1] == "'"):
                break
            j += 2 if (q == "'" and s[j] == "'") else 1
        return _unquote(s[i : j + 1]), j + 1
    j = i
    while j < len(s) and s[j] not in ",}]":
        j += 1
    return s[i:j].strip(), j


def is_ref(value: Any) -> bool:
    """True for an object reference ``{fileID: ...}``."""
    return isinstance(value, dict) and "fileID" in value


def is_null_ref(value: Any) -> bool:
    """True for ``{fileID: 0}`` (an empty reference)."""
    return is_ref(value) and str(value.get("fileID")) == "0" and not value.get("guid")
