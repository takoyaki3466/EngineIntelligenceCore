"""Structured patch JSON (requirements §9.1)::

    {"target_uri": "unity://scene/Assets/Scenes/Main.unity::Player",
     "expected_hash": "sha256:<hex of the target file>",
     "operations": [
        {"op": "set_prop", "component": "PlayerController", "key": "MoveSpeed", "value": 8.5},
        {"op": "bind_event", "source": "m_OnClick", "target_uri": "unity://script/...::C.M"}]}

``expected_hash`` is the SHA-256 of the file that defines the target (``eic patch --dry-run``
prints it) or the target node's ``content_hash``. It is optional for a dry run.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

OPS: dict[str, tuple[tuple[str, ...], tuple[str, ...]]] = {
    # op: (required keys, optional keys)
    "set_prop": (("key", "value"), ("component",)),
    "set_attribute": (("key", "value"), ()),
    "bind_event": (("source", "target_uri"), ("component", "target_component", "mode")),
}
MAX_OPS = 50


class PatchSpecError(ValueError):
    """The patch JSON is malformed."""


@dataclass
class Operation:
    op: str
    args: dict[str, Any]

    def describe(self) -> str:
        if self.op == "bind_event":
            return f"bind_event {self.args['source']} -> {self.args['target_uri']}"
        comp = f"{self.args['component']}." if self.args.get("component") else ""
        return f"{self.op} {comp}{self.args['key']} = {json.dumps(self.args['value'])}"


@dataclass
class PatchSpec:
    target_uri: str
    expected_hash: str  # hex, without the "sha256:" prefix ("" = not given)
    operations: list[Operation] = field(default_factory=list)


def _scalar_ok(v: Any) -> bool:
    if isinstance(v, (str, int, float, bool)) or v is None:
        return True
    if isinstance(v, list):
        return all(isinstance(x, (int, float, str, bool)) for x in v)
    if isinstance(v, dict):
        return all(
            isinstance(k, str) and isinstance(x, (int, float, str, bool)) for k, x in v.items()
        )
    return False


def parse(obj: Any) -> PatchSpec:
    """Validate a decoded patch object."""
    if not isinstance(obj, dict):
        raise PatchSpecError("a patch is a JSON object")
    unknown = set(obj) - {"target_uri", "expected_hash", "operations"}
    if unknown:
        raise PatchSpecError("unknown fields: " + ", ".join(sorted(unknown)))
    target = obj.get("target_uri")
    if not isinstance(target, str) or "://" not in target:
        raise PatchSpecError("target_uri must be a node URI")
    h = obj.get("expected_hash", "")
    if not isinstance(h, str):
        raise PatchSpecError("expected_hash must be a string")
    h = h.strip().lower().removeprefix("sha256:")
    if h and (len(h) != 64 or any(c not in "0123456789abcdef" for c in h)):
        raise PatchSpecError("expected_hash must be sha256:<64 hex digits>")
    ops = obj.get("operations")
    if not isinstance(ops, list) or not ops:
        raise PatchSpecError("operations must be a non-empty list")
    if len(ops) > MAX_OPS:
        raise PatchSpecError(f"at most {MAX_OPS} operations per patch")
    spec = PatchSpec(target, h)
    for i, o in enumerate(ops, 1):
        if not isinstance(o, dict) or o.get("op") not in OPS:
            raise PatchSpecError(f"operation {i}: op must be one of {', '.join(OPS)}")
        name = str(o["op"])
        required, optional = OPS[name]
        missing = [k for k in required if k not in o]
        if missing:
            raise PatchSpecError(f"operation {i} ({name}): missing {', '.join(missing)}")
        extra = set(o) - set(required) - set(optional) - {"op"}
        if extra:
            raise PatchSpecError(f"operation {i} ({name}): unknown {', '.join(sorted(extra))}")
        args = {k: o[k] for k in o if k != "op"}
        for k, v in args.items():
            if k != "value" and not isinstance(v, str):
                raise PatchSpecError(f"operation {i} ({name}): {k} must be a string")
            if k in ("key", "source", "component") and (not v or "\n" in v or ":" in v):
                raise PatchSpecError(f"operation {i} ({name}): invalid {k} {v!r}")
        if "value" in args and not _scalar_ok(args["value"]):
            raise PatchSpecError(
                f"operation {i} ({name}): value must be a scalar or a flat list/object"
            )
        spec.operations.append(Operation(name, args))
    return spec


def load(text_or_path: str, root: Path | None = None) -> PatchSpec:
    """Inline JSON (starts with ``{``) or a path to a JSON file."""
    s = text_or_path.strip()
    if not s.startswith("{"):
        p = Path(s)
        if not p.is_absolute() and root is not None and not p.is_file():
            p = root / p
        try:
            s = p.read_text(encoding="utf-8-sig")
        except OSError as e:
            raise PatchSpecError(f"cannot read patch file {text_or_path}: {e}") from e
    try:
        obj = json.loads(s)
    except ValueError as e:
        raise PatchSpecError(f"patch is not valid JSON: {e}") from e
    return parse(obj)
