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
    # backend "llamacpp" (default): EIC's own llama-server (variant auto|vulkan|cpu), stopped
    # after idle_minutes unused. "ollama" (optional) uses model and url.
    "embedding": {
        "enabled": True,
        "backend": "llamacpp",
        "variant": "auto",
        "idle_minutes": 30,
        "timeout": 120,
        "model": "qwen3-embedding:0.6b",
        "url": "http://localhost:11434",
    },
    # Per-intent weights of S = we*E + wl*L + ws*D + wg*G + wh*H (requirements 5.1).
    "weights": {
        "locate": {"exact": 1.0, "lexical": 0.4, "semantic": 0.2, "graph": 0.3, "history": 0.1},
        "inspect": {"exact": 1.0, "lexical": 0.3, "semantic": 0.1, "graph": 0.4, "history": 0.1},
        "debug": {"exact": 0.5, "lexical": 1.0, "semantic": 0.5, "graph": 0.6, "history": 0.4},
        "impact": {"exact": 0.8, "lexical": 0.3, "semantic": 0.3, "graph": 1.0, "history": 0.3},
        "search": {"exact": 0.4, "lexical": 0.8, "semantic": 0.8, "graph": 0.4, "history": 0.1},
        "prepare": {"exact": 0.9, "lexical": 0.4, "semantic": 0.3, "graph": 0.8, "history": 0.2},
    },
    "history": {"git": True},
    "limit": 20,
}
SIGNALS = ("exact", "lexical", "semantic", "graph", "history")

GITIGNORE = "index.db\nindex.db-*\ninbox/\nlogs/\ncache/\nbackups/\n"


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


def weights_for(cfg: dict[str, Any], intent: str) -> dict[str, float]:
    """Weights of one intent. A flat (v1) ``weights`` object applies to every intent."""
    w = cfg.get("weights", {})
    default = DEFAULT_CONFIG["weights"][intent]
    flat = any(isinstance(w.get(k), (int, float)) for k in SIGNALS)  # v1: every intent
    src = w if flat else (w.get(intent) or {})
    return {k: float(src.get(k, default[k])) for k in SIGNALS}


def write_default_files(root: Path, engine: str = "") -> None:
    """Create ``.eic/`` with config.json, inbox/, logs/ and .gitignore. An existing config is
    kept except for ``engine``, which records the engine chosen at init."""
    d = eic_dir(root)
    (d / "inbox").mkdir(parents=True, exist_ok=True)
    (d / "logs").mkdir(parents=True, exist_ok=True)
    cfg = d / "config.json"
    data = load_config(root) if cfg.exists() else copy.deepcopy(DEFAULT_CONFIG)
    if engine:
        data = {"engine": engine, **{k: v for k, v in data.items() if k != "engine"}}
    if engine or not cfg.exists():
        cfg.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    (d / ".gitignore").write_text(GITIGNORE, encoding="utf-8")
