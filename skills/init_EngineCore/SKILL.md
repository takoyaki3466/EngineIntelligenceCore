---
name: init_EngineCore
description: Add Engine Intelligence Core (EIC) to the current game project (Unity, Roblox or Unreal) - build its .eic/ index and register it in the project's AGENTS.md so agents query structure, wiring and impact instead of reading whole scenes. Use with /init_EngineCore.
disable-model-invocation: true
---

# init_EngineCore

Run only when the user types `/init_EngineCore` (an optional argument is the project folder;
default: the current working folder).

## Steps

1. Check that EIC is installed: `eic --version`. If the command is missing, tell the user that
   EIC is not installed (see `INSTALL_FOR_AGENTS.md` in the EIC folder) and stop.
2. Find the engine of the target folder:
   - Unity: `ProjectSettings/ProjectVersion.txt` and `Assets/`
   - Roblox: `*.project.json` (Rojo) or `*.rbxlx`
   - Unreal: `*.uproject`
   If none or more than one matches, ask the user which engine (`unity`, `roblox`, `unreal`).
   If the folder already has `.eic/`, say so; `eic init` keeps its config and rebuilds the index.
3. Build the index: `eic init "<folder>" --engine <engine>`. Report the engine, units, the
   `embedding:` line and seconds from its output. It needs the embedding model: if `eic embed
   status` says it is missing, `eic init` downloads it first (about 700 MB; tell the user). If it
   stops with `E-EMBED`, show the message and ask whether to retry after `eic model pull` or to
   run `eic init ... --no-embed` (no semantic search).
4. Register it: `eic agents-md "<folder>"`. This adds one line (ending in `<!-- eic -->`) to the
   `## Directory Map` of `<folder>/AGENTS.md`, or creates AGENTS.md when there is none. Nothing
   else in the project is changed.
5. Run `eic status --root "<folder>"` and finish with a report of at most 5 lines.

## Usage to show at the end (3 lines)

- Overview `eic status`, `eic scene-map [scene] --depth 2`; search `eic query <text>`.
- Details `eic inspect <target>`, `eic wiring <Class>`, `eic read <target> [--lines A:B]`.
- Change impact `eic impact <target>` or `eic impact --git`; add `--json` for machine output.
