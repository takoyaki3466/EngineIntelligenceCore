---
name: update_Engine
description: Check GitHub for a newer Engine Intelligence Core (EIC) release by comparing the pyproject.toml version of the local git clone with its upstream, and update (git pull + pip install -e) only when the upstream is newer. Use with /update_Engine.
disable-model-invocation: true
---

# update_Engine

Run only when the user types `/update_Engine`.

## Steps

1. Compare versions without changing anything: `eic self-update --check`.
   - `result: up-to-date` → report the local and upstream versions and stop.
   - `result: available` → go on.
   - Exit 5 "not a git clone" or "not installed from a source folder" → tell the user that
     automatic updates need a `git clone` of https://github.com/takoyaki3466/EngineIntelligenceCore
     installed with `pip install -e .`, and stop.
   - Exit 4 (no upstream branch) or 6 (git failed) → report the message and stop.
2. Update: `eic self-update`. It refuses (exit 6) when the clone has uncommitted changes to
   tracked files; report that and stop without stashing or discarding anything.
3. Confirm: `eic --version`. Report in at most 3 lines: the old and new versions and that
   existing project indexes are updated by the next `eic` command (or rebuilt with
   `/remap_EngineCore` if the release notes ask for it).
