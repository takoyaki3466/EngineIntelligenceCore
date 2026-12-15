"""Unreal adapter: macro-aware C++ extraction, asset paths, binary assets and the inbox, logs."""

from __future__ import annotations

import json
import shutil
from collections.abc import Iterator
from pathlib import Path

import pytest
from conftest import FIXTURES, edges_from, node_id

from eic import inbox
from eic.adapters.unreal.adapter import UnrealAdapter, game_path
from eic.adapters.unreal.cpp import asset_path, blank_macros, parse_cpp
from eic.adapters.unreal.logs import read_unreal_errors
from eic.indexer import index_path, init_project, make_adapter, run_update
from eic.logs import close_logging
from eic.store.db import Store

H = "unreal://code/Source/UnrealMin/Public/MyCharacter.h"
CPP = "unreal://code/Source/UnrealMin/Private/MyCharacter.cpp"
BP = "Content/Blueprints/BP_Explosion.uasset"


@pytest.fixture
def ue(tmp_path: Path) -> Path:
    dst = tmp_path / "unreal_min"
    shutil.copytree(FIXTURES / "unreal_min", dst)
    return dst


@pytest.fixture
def ustore(ue: Path) -> Iterator[Store]:
    init_project(ue, engine="unreal")
    store = Store(index_path(ue))
    yield store
    store.close()
    close_logging()


def test_blank_macros_keeps_lines() -> None:
    src = b'UCLASS(meta=(A="x)"))\nclass GAME_API AX : public AActor\n{\n GENERATED_BODY()\n};\n'
    out, macros = blank_macros(src)
    assert len(out) == len(src) and out.count(b"\n") == src.count(b"\n")
    assert b"UCLASS" not in out and b"GAME_API" not in out and b"GENERATED_BODY" not in out
    assert [m.name for m in macros] == ["UCLASS", "GENERATED_BODY"]
    assert macros[0].args == 'meta=(A="x)")'


def test_parse_header_and_source() -> None:
    root = FIXTURES / "unreal_min/Source/UnrealMin"
    h = parse_cpp((root / "Public/MyCharacter.h").read_bytes())
    assert not h.has_errors
    by = {s.qualname: s for s in h.symbols}
    assert by["AMyCharacter"].reflected == "UCLASS" and by["AMyCharacter"].bases == ["ACharacter"]
    assert by["AMyCharacter.TakeHit"].reflected == "UFUNCTION"
    assert "BlueprintCallable" in by["AMyCharacter.TakeHit"].specifiers
    assert by["AMyCharacter.Health"].kind == "field"
    assert "AMyCharacter.HitCount" not in by  # plain fields stay out
    assert by["FOnDied"].kind == "delegate"
    c = parse_cpp((root / "Private/MyCharacter.cpp").read_bytes())
    die = next(s for s in c.symbols if s.qualname == "AMyCharacter.Die")
    assert die.definition and {x.name for x in die.calls} >= {"Broadcast", "Heal", "SpawnActor"}
    assert [a.path for a in die.assets] == ["/Game/Blueprints/BP_Explosion"]
    assert asset_path("/Game/BP/BP_X.BP_X_C") == "/Game/BP/BP_X" and asset_path("hello") is None
    assert game_path("Plugins/Fx/Content/M/Mat.uasset") == "/Fx/M/Mat"


def test_graph(ustore: Store) -> None:
    calls = edges_from(ustore, f"{CPP}::AMyCharacter.TakeHit", "CALLS")
    assert (f"{CPP}::AMyCharacter.Die", "likely") in calls
    heal = edges_from(ustore, f"{CPP}::AMyCharacter.Die", "CALLS")
    assert ("unreal://code/Source/UnrealMin/Public/HealthComponent.h::UHealthComponent.Heal",
            "likely") in heal  # fmt: skip
    refs = edges_from(ustore, f"{CPP}::AMyCharacter.Die", "REFS_ASSET")
    assert refs == [(f"unreal://asset/{BP}", "dynamic_suspect")]
    assert edges_from(ustore, CPP, "IMPORTS")[0] == (H, "confirmed")
    # engine base classes are external, not unresolved
    row = ustore.conn.execute(
        "SELECT e.attrs_json FROM edges e JOIN nodes s ON s.id=e.src_id "
        "WHERE s.uri=? AND e.rel='INHERITS'",
        (f"{H}::AMyCharacter",),
    ).fetchone()
    assert json.loads(row[0]).get("external") is True
    bp = ustore.conn.execute(
        "SELECT attrs_json FROM nodes WHERE uri=?", (f"unreal://asset/{BP}",)
    ).fetchone()
    assert json.loads(bp[0])["unindexed"] is True
    umap = ustore.conn.execute(
        "SELECT attrs_json FROM nodes WHERE uri='unreal://asset/Content/Maps/Arena.umap'"
    ).fetchone()
    assert json.loads(umap[0])["scene"] is True


def test_inbox_export_indexes_a_blueprint(ustore: Store, ue: Path) -> None:
    rec = (FIXTURES / "inbox/unreal_bp_explosion.jsonl").read_text(encoding="utf-8")
    inbox.write_lines(ue, [json.loads(rec)], "bp")
    run_update(ustore, make_adapter(ustore, ue))
    a = json.loads(
        ustore.conn.execute(
            "SELECT attrs_json FROM nodes WHERE uri=?", (f"unreal://asset/{BP}",)
        ).fetchone()[0]
    )
    assert a["inbox"] is True and "unindexed" not in a
    bp_root = "unreal://blueprint/Game/Blueprints/BP_Explosion"
    node_id(ustore, bp_root)
    take_hit = f"{H}::AMyCharacter.TakeHit"
    assert edges_from(ustore, f"{bp_root}::EventGraph/CallTakeHit", "CALLS") == [
        (take_hit, "confirmed")
    ]
    assert edges_from(ustore, f"unreal://asset/{BP}", "CONTAINS") == [(bp_root, "confirmed")]
    # an asset edit re-extracts the asset unit; the export state keeps it indexed
    (ue / BP).write_bytes((ue / BP).read_bytes() + b"x")
    run_update(ustore, make_adapter(ustore, ue))
    a = json.loads(
        ustore.conn.execute(
            "SELECT attrs_json FROM nodes WHERE uri=?", (f"unreal://asset/{BP}",)
        ).fetchone()[0]
    )
    assert a["inbox"] is True and "unindexed" not in a


def test_logs(ue: Path) -> None:
    errs = read_unreal_errors(ue)
    kinds = [(e.kind, e.file, e.line) for e in errs]
    assert ("compile", "Source/UnrealMin/Private/MyCharacter.cpp", 25) in kinds
    assert ("compile", BP, 0) in kinds
    accessed = [e for e in errs if "Accessed None" in e.message]
    assert len(accessed) == 2 and all("ExecuteUbergraph" in e.stack for e in accessed)
    info = UnrealAdapter.detect(ue)
    assert info is not None and info.version == "5.4"


def test_errors_dedup_and_link(ustore: Store) -> None:
    rows = ustore.conn.execute(
        "SELECT attrs_json FROM nodes WHERE kind='error' ORDER BY id"
    ).fetchall()
    attrs = [json.loads(r[0]) for r in rows]
    accessed = [a for a in attrs if "Accessed None" in a["message"]]
    assert len(accessed) == 1 and accessed[0]["count"] == 2


def test_blank_macros_comments_unbalanced_and_non_utf8() -> None:
    src = b"// UFUNCTION(old\nUFUNCTION(\nvoid A();\nUCLASS()\nclass B {};\n"
    out, macros = blank_macros(src)
    assert b"// UFUNCTION(old" in out  # comments untouched
    assert b"void A();" in out and b"class B" in out  # an unbalanced macro does not eat the file
    assert [m.name for m in macros] == ["UCLASS"]
    raw = b"// \xff\xfe\nUCLASS()\nclass C {};\n"
    f = parse_cpp(raw)
    assert [s.name for s in f.symbols] == ["C"] and f.symbols[0].reflected == "UCLASS"
