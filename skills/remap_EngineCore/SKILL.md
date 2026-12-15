---
name: remap_EngineCore
description: Reset Engine Intelligence Core (EIC) data and learning in the current project - delete the .eic index, query logs, feedback, caches, replayed inbox, patch backups and tuned weights - and rebuild the index with the saved engine. Use with /remap_EngineCore.
disable-model-invocation: true
---

# remap_EngineCore

Run only when the user types `/remap_EngineCore` (an optional argument is the project folder;
default: the nearest folder with `.eic/` at or above the current one).

## Steps

1. List what would go, without deleting: `eic remap` (add `--root "<folder>"` when an argument
   was given). Exit 3 means there is no `.eic/` here: say so and stop.
2. Show the list to the user and ask for confirmation. It removes `.eic/index.db` (with query
   logs and feedback), `cache/`, `logs/`, `inbox/done/` and `backups/`, and resets `weights` in
   `config.json`. It keeps the engine, `exclude`, embedding settings, `bench.jsonl` and
   unapplied `inbox/*.jsonl`. Patch backups cannot be recovered afterwards.
3. Only after the user agrees: `eic remap --yes` (same `--root`).
4. Report in at most 3 lines: the engine, the node and edge counts from the output, and that
   editor exports (Unreal Blueprint data) come back the next time the editor plugin exports.
