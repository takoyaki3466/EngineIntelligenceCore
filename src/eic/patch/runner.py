"""Run a structured patch (requirements §9.2): plan -> optimistic lock -> dry-run diff and
impact, or backup -> write -> verify (syntax, index update, target still there, no new
unresolved references) -> automatic rollback on failure.
"""

from __future__ import annotations

import difflib
import json
import os
import shutil
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from eic.adapters.base import EngineAdapter, NotImplementedPhase, safe_path, sha256_bytes
from eic.config import eic_dir
from eic.graph import query as q
from eic.patch.plan import FileEdit, PatchPlan, PatchUnsupported, PlanRequest
from eic.patch.spec import PatchSpec
from eic.store.db import Store

MAX_DIFF_LINES = 200
MAX_IMPACT = 10


class PatchRejected(Exception):
    """Lock mismatch or failed verification (rolled back); exit code 6."""


@dataclass
class PatchResult:
    applied: bool
    lock_file: str
    current_hash: str
    diff: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    impact: list[str] = field(default_factory=list)
    backup: str = ""
    target_id: int | None = None


def file_hash(root: Path, rel: str) -> str:
    p = safe_path(root, rel)
    return sha256_bytes(p.read_bytes()) if p.is_file() else ""


def _diff(edit: FileEdit) -> list[str]:
    old = (edit.old or "").splitlines(keepends=False)
    new = edit.new.splitlines(keepends=False)
    a = f"a/{edit.rel}" if edit.old is not None else "/dev/null"
    return list(difflib.unified_diff(old, new, a, f"b/{edit.rel}", n=2, lineterm=""))


def _impact(store: Store, target: Any) -> list[str]:
    found = q.impact(store.conn, [target], 2)
    return [f.uri for f in found[:MAX_IMPACT]]


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.eic-tmp")
    with tmp.open("w", encoding="utf-8", newline="") as fh:
        fh.write(text)
    os.replace(tmp, path)


def backup(root: Path, plan: PatchPlan) -> Path:
    """Copy every file the plan touches to ``.eic/backups/<time>/`` with a manifest."""
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%f")
    d = eic_dir(root) / "backups" / stamp
    d.mkdir(parents=True, exist_ok=False)
    manifest: list[dict[str, Any]] = []
    for e in plan.edits:
        src = safe_path(root, e.rel)
        existed = src.is_file()
        if existed:
            dst = d / "files" / e.rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst)
        manifest.append({"rel": e.rel, "existed": existed})
    (d / "manifest.json").write_text(json.dumps(manifest, indent=1), encoding="utf-8")
    return d


def restore(root: Path, d: Path) -> list[str]:
    """Put the files of backup ``d`` back (and remove files the patch created). Keeps going
    on errors; returns the files it could not restore."""
    manifest = json.loads((d / "manifest.json").read_text(encoding="utf-8"))
    failed: list[str] = []
    for item in manifest:
        try:
            target = safe_path(root, item["rel"])
            tmp = target.with_name(f".{target.name}.eic-tmp")
            if tmp.exists():
                tmp.unlink()
            if item["existed"]:
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(d / "files" / item["rel"], tmp)
                os.replace(tmp, target)
            elif target.is_file():
                target.unlink()
        except OSError:
            failed.append(item["rel"])
    return failed


def _plan(adapter: EngineAdapter, store: Store, spec: PatchSpec) -> PatchPlan:
    try:
        plan = adapter.plan_patch(PlanRequest(spec, store.conn))
    except NotImplementedPhase as e:
        raise PatchUnsupported(f"{adapter.engine} patches are not supported") from e
    if not isinstance(plan, PatchPlan):
        raise PatchUnsupported(f"{adapter.engine} returned no patch plan")
    return plan


def run_patch(
    store: Store,
    adapter: EngineAdapter,
    spec: PatchSpec,
    apply: bool,
    update: Any,
) -> PatchResult:
    """Dry run unless ``apply``. ``update(store, adapter)`` re-indexes after a write.
    Raises PatchRejected (exit 6), PatchUnsupported (5), PatchInvalid (2), LookupError (4)."""
    root = adapter.root
    target = store.conn.execute("SELECT * FROM nodes WHERE uri=?", (spec.target_uri,)).fetchone()
    if target is None:
        raise LookupError(f"no node {spec.target_uri} in the index")
    plan = _plan(adapter, store, spec)
    current = file_hash(root, plan.lock_file)
    res = PatchResult(False, plan.lock_file, current, notes=list(plan.notes))
    res.target_id = int(target["id"])
    for e in plan.edits:
        res.diff += _diff(e)
    if len(res.diff) > MAX_DIFF_LINES:
        more = len(res.diff) - MAX_DIFF_LINES
        res.diff = res.diff[:MAX_DIFF_LINES] + [f"... ({more} more lines)"]
    res.impact = _impact(store, target)
    accepted = {current}
    if plan.lock_file == target["source_path"]:  # the node hash covers the same file
        accepted.add(str(target["content_hash"]))
    if spec.expected_hash and spec.expected_hash not in accepted:
        raise PatchRejected(
            f"expected_hash does not match {plan.lock_file} (now sha256:{current}); "
            "re-read the target and dry-run again"
        )
    if not apply:
        return res
    if not spec.expected_hash:
        raise PatchRejected("--apply needs expected_hash (take it from --dry-run)")
    if all(e.old == e.new for e in plan.edits):
        res.notes.append("no change: the values are already set")
        return res
    for e in plan.edits:  # syntax before touching anything
        err = adapter.verify_patch(e)
        if err:
            raise PatchRejected(f"{e.rel}: {err}; nothing written")
    files = {e.rel for e in plan.edits} | {str(target["source_path"])}
    before = _unresolved(store, files)
    bdir = backup(root, plan)
    res.backup = bdir.relative_to(root).as_posix()
    try:
        for e in plan.edits:
            _write(safe_path(root, e.rel), e.new)
        update(store, adapter)
        problem = _check_after(store, spec.target_uri, files, before)
    except Exception as e:  # noqa: BLE001 - anything after writing must roll back
        problem = f"{type(e).__name__}: {e}"
    if problem:
        failed = restore(root, bdir)
        try:
            update(store, adapter)
        except Exception as e:  # noqa: BLE001 - report, the files are what matters
            problem += f"; re-index after rollback failed ({e}): run `eic update`"
        if failed:
            raise PatchRejected(
                f"verification failed ({problem}) and {', '.join(failed)} could not be "
                f"restored: copy them back from {res.backup}/files by hand"
            )
        raise PatchRejected(f"verification failed, rolled back from {res.backup}: {problem}")
    res.applied = True
    return res


def _unresolved(store: Store, files: set[str]) -> int:
    """Unresolved, non-external references leaving nodes of ``files``."""
    marks = ",".join("?" * len(files))
    row = store.conn.execute(
        "SELECT COUNT(*) FROM edges e JOIN nodes n ON n.id=e.src_id "
        f"WHERE n.source_path IN ({marks}) AND e.dst_id IS NULL "
        "AND e.confidence='unresolved' "
        "AND COALESCE(json_extract(e.attrs_json, '$.external'), 0) = 0",
        sorted(files),
    ).fetchone()
    return int(row[0])


def _check_after(store: Store, uri: str, files: set[str], unresolved_before: int) -> str:
    if store.conn.execute("SELECT 1 FROM nodes WHERE uri=?", (uri,)).fetchone() is None:
        return f"{uri} is gone from the index"
    after = _unresolved(store, files)
    if after > unresolved_before:
        return f"unresolved references rose from {unresolved_before} to {after}"
    return ""
