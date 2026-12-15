"""Adapter detection order."""

from __future__ import annotations

from pathlib import Path

from eic.adapters.base import EngineAdapter, EngineInfo
from eic.adapters.dummy import DummyAdapter
from eic.adapters.unity.adapter import UnityAdapter

ADAPTERS: list[type[EngineAdapter]] = [UnityAdapter, DummyAdapter]
# Engines a user chooses from at `eic init` (roblox and unreal arrive in P5).
ENGINES = ("unity", "roblox", "unreal")


def detect(root: Path) -> tuple[type[EngineAdapter], EngineInfo] | None:
    """Return the first adapter class that recognises ``root``."""
    for cls in ADAPTERS:
        info = cls.detect(root)
        if info is not None:
            return cls, info
    return None


def adapter_for(engine: str) -> type[EngineAdapter] | None:
    """Look an adapter class up by engine name."""
    for cls in ADAPTERS:
        if cls.engine == engine:
            return cls
    return None
