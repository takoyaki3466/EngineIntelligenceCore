"""Read and write ``.eic/config.json`` with defaults."""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

EIC_DIR = ".eic"

DEFAULT_CONFIG: dict[str, Any] = {
    "version": 1,
    "exclude": ["Library/**", "Temp/**", "Logs/**", "obj/**", ".eic/**"],
    "embedding": {"enabled": False, "backend": "ollama", "model": "nomic-embed-text"},
    "weights": {"exact": 1.0, "lexical": 0.6, "semantic": 0.0, "graph": 0.8, "history": 0.2},
    "limit": 20,
}

GITIGNORE = "index.db\nindex.db-*\ninbox/\nlogs/\n"


class ConfigError(ValueError):
    """``.eic/config.json`` is unreadable or malformed."""


def eic_dir(root: Path) -> Path:
    """Return ``<root>/.eic``."""
    return root / EIC_DIR


def _merge(base: dict[str, Any], over: dict[str, Any]) -> dict[str, Any]:
    out = copy.deepcopy(base)
    for key, value in over.items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = _merge(out[key], value)
        else:
            out[key] = value
    return out


def load_config(root: Path) -> dict[str, Any]:
    """Load the config, filling missing keys from the defaults."""
    path = eic_dir(root) / "config.json"
    if not path.exists():
        return copy.deepcopy(DEFAULT_CONFIG)
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as e:
        raise ConfigError(f"cannot read {path}: {e}") from e
    if not isinstance(data, dict):
        raise ConfigError(f"{path} must contain a JSON object")
    return _merge(DEFAULT_CONFIG, data)


def write_default_files(root: Path) -> None:
    """Create ``.eic/`` with config.json, inbox/, logs/ and .gitignore (keeps existing config)."""
    d = eic_dir(root)
    (d / "inbox").mkdir(parents=True, exist_ok=True)
    (d / "logs").mkdir(parents=True, exist_ok=True)
    cfg = d / "config.json"
    if not cfg.exists():
        cfg.write_text(json.dumps(DEFAULT_CONFIG, indent=2) + "\n", encoding="utf-8")
    (d / ".gitignore").write_text(GITIGNORE, encoding="utf-8")
