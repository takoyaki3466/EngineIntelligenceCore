"""``*.rbxlx`` (Roblox XML place/model files): instances, scalar properties, script sources.

The files are local project files; they are parsed with the standard library.
"""

from __future__ import annotations

import xml.etree.ElementTree as ET
from dataclasses import dataclass, field

SCALARS = {"string", "bool", "int", "int64", "float", "double", "token", "BinaryString"}
SCRIPT_CLASSES = {"Script", "LocalScript", "ModuleScript"}


@dataclass
class XmlInst:
    """One ``<Item>``."""

    path: str
    class_name: str
    referent: str
    props: dict[str, str] = field(default_factory=dict)
    source: str | None = None
    source_line: int = 0  # line of the Source text inside the .rbxlx
    children: list[str] = field(default_factory=list)


def parse_rbxlx(text: str) -> list[XmlInst]:
    """All items, parents before children. Raises ValueError on malformed XML."""
    try:
        root = ET.fromstring(text)
    except ET.ParseError as e:
        raise ValueError(str(e)) from e
    lines = text.splitlines()
    out: list[XmlInst] = []

    def walk(item: ET.Element, parent: str) -> str:
        props_el = item.find("Properties")
        name = item.get("class", "Instance")
        props: dict[str, str] = {}
        source: str | None = None
        if props_el is not None:
            for p in props_el:
                key = p.get("name", "")
                if key == "Name":
                    name = p.text or name
                elif key == "Source":
                    source = p.text or ""
                elif p.tag in SCALARS and key:
                    props[key] = (p.text or "").strip()
        path = f"{parent}/{name}" if parent else name
        inst = XmlInst(path, item.get("class", "Instance"), item.get("referent", ""), props)
        if source is not None and inst.class_name in SCRIPT_CLASSES:
            inst.source = source
            first = source.splitlines()[0] if source.strip() else ""
            inst.source_line = next(
                (i + 1 for i, ln in enumerate(lines) if first and first in ln), 0
            )
        out.append(inst)
        for child in item.findall("Item"):
            inst.children.append(walk(child, path))
        return path

    for item in root.findall("Item"):
        walk(item, "")
    return out
