"""Adapter detection order."""

from __future__ import annotations

from pathlib import Path

from eic.adapters.base import EngineAdapter, EngineInfo
from eic.adapters.dummy import DummyAdapter
from eic.adapters.roblox.adapter import RobloxAdapter
from eic.adapters.unity.adapter import UnityAdapter
from eic.adapters.unreal.adapter import UnrealAdapter

ADAPTERS: list[type[EngineAdapter]] = [UnityAdapter, RobloxAdapter, UnrealAdapter, DummyAdapter]
# Engines a user chooses from at `eic init`.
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
