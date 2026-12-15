---
name: reset_EngineCore
description: Remove everything Engine Intelligence Core (EIC) added to the current project - the whole .eic/ folder and the EIC line in AGENTS.md - leaving the game project's own files untouched. Use with /reset_EngineCore.
disable-model-invocation: true
---

# reset_EngineCore

Run only when the user types `/reset_EngineCore` (an optional argument is the project folder;
default: the nearest folder with `.eic/` at or above the current one).

## Steps

1. List what would go, without deleting: `eic reset` (add `--root "<folder>"` when an argument
   was given). Exit 3 means there is no `.eic/` here: say so and stop.
2. Show the list to the user and ask for confirmation. `.eic/` holds the index, config, logs,
   inbox and patch backups; none of it can be recovered afterwards. Lines of AGENTS.md other
   than the one ending in `<!-- eic -->` are kept, and AGENTS.md itself is not deleted.
3. Only after the user agrees: `eic reset --yes` (same `--root`).
4. Report in at most 2 lines what was removed. Mention that editor plugins copied into the
   project by hand (for example `Assets/Editor/Eic*`, the Roblox plugin, `Plugins/EicExporter`)
   and the `eic` program itself are not removed; `/init_EngineCore` adds EIC again.
