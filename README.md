# Engine Intelligence Core (EIC)

## [日本語版READMEはこちらをクリック](README_ja.md)

A command-line tool that indexes a game-engine project into one SQLite graph so that AI
coding agents can ask about structure, wiring and change impact without reading whole
scene files. Every answer says how sure it is: `confirmed`, `likely`, `guess`,
`dynamic_suspect`, `unindexed` or `unresolved`.

Engines: **Unity** (C#, scenes, prefabs, GUIDs), **Roblox** (Rojo projects, Luau, `.rbxlx`) and
**Unreal** (C++ with UE macros, `.uproject`, binary assets through an editor export). Design and specs are in [docs/](docs/README.md)
(overall plan: [docs/spec/design.md](docs/spec/design.md), current work: [docs/SPEC.md](docs/SPEC.md)).

## Install

Requires Python 3.12+.

```powershell
pip install -e ".[dev,learn]"
eic model pull          # llama-server (Vulkan + CPU builds) and the embedding model, ~700 MB
eic embed status
eic --help
```

`python -m eic` works the same way. `eic model pull` downloads a pinned llama.cpp build
(b13516) into `runtime/` and `Qwen3-Embedding-0.6B-Q8_0.gguf` into `models/` of this folder
(override with `EIC_HOME`) and checks their SHA256; `eic init` does it by itself when they are
missing. Use `--no-embed` on any command to run without embeddings.

## Quick start (Unity)

```powershell
cd C:\path\to\MyUnityProject      # has Assets/ and ProjectSettings/ProjectVersion.txt
eic init .
eic status
eic scene-map Main --depth 2
eic inspect "unity://scene/Assets/Scenes/Main.unity::Canvas/HUD/HealthBar"
eic wiring GameOverUI
eic impact Assets/Scripts/HealthBar.cs
eic impact --git
eic read PlayerController.ApplyDamage
```

Before each query EIC checks file timestamps and updates the index if something changed
(`--no-update` skips this and reports `status: stale`).

## Use from AI agents (skills)

EIC ships four skills for Claude Code, Codex CLI and Gemini CLI in [skills/](skills/).

**Install with an agent.** Unpack or clone this repository, then give your agent the folder and
[INSTALL_FOR_AGENTS.md](INSTALL_FOR_AGENTS.md), for example:

> Install the tool in `C:\tools\engine_intelligence_core` following its INSTALL_FOR_AGENTS.md.

The agent checks Python, runs `pip install -e`, copies the skills into its own skill folder
(`~/.claude/skills/`, `~/.codex/skills/`, `~/.gemini/skills/` or a Gemini custom command) and adds
one line about EIC to the AGENTS.md of its working folder. Use `git clone` (not a zip) if you
want `/update_Engine` to work.

| Skill | What it does |
|---|---|
| `/init_EngineCore` | In a game project: detect the engine (or ask), `eic init`, and add a line to the project's AGENTS.md (`eic agents-md`) so agents ask EIC before reading scenes |
| `/update_Engine` | `eic self-update --check`; if the `pyproject.toml` version on GitHub is newer, `git pull --ff-only` and `pip install -e` |
| `/remap_EngineCore` | Show, confirm, then `eic remap --yes`: delete the index, query logs, feedback, caches, replayed inbox, patch backups and tuned weights, and rebuild with the saved engine |
| `/reset_EngineCore` | Show, confirm, then `eic reset --yes`: delete `.eic/` and the EIC line in AGENTS.md |

**Manual install.** `pip install -e .`, then copy each `skills/<name>/` folder into your agent's
skill folder (for Claude Code: `%USERPROFILE%\.claude\skills\`).

A typical session in a game project:

```text
/init_EngineCore                 # once per project
eic query "who calls ApplyDamage" --json
eic impact --git                 # before committing
/remap_EngineCore                # if the index or the tuned weights went wrong
```

## Commands

| Command | What it does |
|---|---|
| `eic init [path] [--engine unity\|roblox\|unreal]` | Choose the engine (asked in a terminal, the detected one is the default), create `.eic/`, build the index; the choice is saved as `engine` in `config.json` |
| `eic update [--full]` | Incremental update (`--full` rebuilds) |
| `eic status` | Freshness, node and edge counts, unresolved / unindexed counts |
| `eic scene-map [scene] [--depth N]` | Hierarchy skeleton; Transform and default-only components are folded |
| `eic inspect <target>` | Node, components, overridden values, events and references |
| `eic wiring <target>` | Code <-> scene / UI / event links in both directions |
| `eic impact <target...> \| --git [--depth N]` | Files, scenes and prefabs that depend on the targets |
| `eic read <target> [--lines A:B]` | Source lines (refuses paths outside the project) |
| `eic query <text> [--intent I] [--level L0\|L1\|L2]` | Adaptive search: exact, FTS5, optional embeddings, graph |
| `eic errors [--dedup]` | Compile and runtime errors; `--dedup` groups them (count, first, last, related nodes) |
| `eic feedback --session ID --useful URI... [--failed]` / `--summary` | Label a session; `--summary` shows L3 promotion, retry and error-convergence rates |
| `eic bench [--suite FILE] [--config A,B,C]` | A grep+read baseline vs B structure index vs C embeddings+learned weights |
| `eic tune [--suite FILE] [--method grid\|logreg\|gbdt] [--apply]` | Fit per-intent weights; written only if no suite task regresses |
| `eic inbox-serve [--port 7781]` | Localhost HTTP endpoint (`POST /delta`, `POST /errors`) for the Roblox Studio plugin |
| `eic patch <file\|json> [--dry-run\|--apply]` | Structured patch by node URI: diff, impact and lock hash (default dry run), or apply with backup, verification and rollback |
| `eic agents-md [path] [--remove]` | Add (or remove) the EIC line, marked `<!-- eic -->`, in the folder's AGENTS.md (created if missing) |
| `eic remap [--yes]` | List, or with `--yes` delete, the index, logs, caches, `inbox/done/`, `backups/` and tuned weights, then rebuild with the saved engine (engine, `exclude`, embedding settings, `bench.jsonl` and pending inbox files are kept) |
| `eic reset [--yes]` | List, or with `--yes` delete, `.eic/` and the EIC line of AGENTS.md |
| `eic model pull [--variant all\|vulkan\|cpu]` | Download and verify (SHA256) llama-server and the embedding model; a second run only verifies |
| `eic embed status` / `eic embed stop` | Installed builds, model and the running server (URL, idle time) / stop it now |
| `eic self-update [--check]` | Compare the `pyproject.toml` version of this git clone with its upstream; if newer, `git pull --ff-only` and `pip install -e` (refuses with uncommitted changes) |

A `<target>` may be a URI, a project-relative path, a qualified name
(`PlayerController.ApplyDamage`), a hierarchy path (`Canvas/HUD/HealthBar`) or a name.

Common options: `--root`, `--json`, `--limit N` (default 20), `--no-update`, `--no-embed`,
`--session ID`, `-v`.

Exit codes: 0 ok, 1 internal error, 2 bad arguments, 3 no index, 4 target not found,
5 not implemented yet, 6 rejected (a tuned weight set failed the regression gate; P6 patches),
7 `E-EMBED` (embeddings are enabled but the model could not be fetched, started or reached;
the message says to run `eic model pull` / `eic embed status`, or to pass `--no-embed`).

## Output

```text
TASK: wiring GameOverUI.ShowGameOver
ROUTE: exact+graph

FINDINGS:
- BINDS_EVENT <-: unity://scene/Assets/Scenes/Main.unity::Canvas/RetryButton#Button
  source: Assets/Scenes/Main.unity:98-121
  confidence: confirmed
  evidence: BINDS_EVENT from unity://scene/Assets/Scenes/Main.unity::Canvas/RetryButton#Button (m_OnClick -> GameOverUI.ShowGameOver)

NEXT:
- 1 calls into engine/runtime APIs hidden (external)

INDEX:
- status: fresh
- unresolved_refs: 1
- unindexed_files: 0
```

`--json` prints the same content as JSON.

URIs follow `{engine}://{domain}/{path}::{qualname}`: `unity://script/...::Class.Method`,
`unity://scene/...::Canvas/HUD#Component`, `unity://prefab/...`, `unity://asset/<path>`.

## How it works

```mermaid
flowchart LR
    CLI["eic CLI<br/>cli.py"] --> IDX["indexer.py<br/>scan, extract, apply, resolve"]
    CLI --> Q["graph/query.py<br/>scene-map, inspect, wiring, impact"]
    IDX --> AD["EngineAdapter<br/>adapters/base.py"]
    AD --> U["Unity adapter<br/>.meta GUIDs, Unity YAML, tree-sitter C#"]
    AD --> D["Dummy adapter (tests)"]
    IDX --> ST[("SQLite<br/>.eic/index.db")]
    IDX --> RS["graph/resolve.py<br/>confidence"]
    RS --> ST
    Q --> ST
    Q --> OUT["output.py<br/>text / JSON"]
```

- **Incremental update**: each asset and its `.meta` form a unit. Changed units are
  re-extracted; nodes keep their ids when their URI stays the same, and only nodes whose
  `content_hash` changed are written.
- **Resolution**: references by name (C# calls, base types) and by GUID are re-resolved over
  the whole graph after every update, so links across files never go stale.
- **Confidence**: GUID, serialized and event links are `confirmed`; a unique name match is
  `likely`; several candidates are `guess`; `SendMessage("X")`, `Invoke`, `GetComponent("X")`,
  `Find("X")` are `dynamic_suspect`; a missing GUID is `unresolved`. Unity and .NET APIs are
  marked `external` and not counted as unresolved.

## Search (`eic query`)

- **Routing**: `--intent locate|inspect|debug|impact|search|prepare`, or a guess from the text
  (a URI -> inspect, one identifier -> locate, exception names or stack traces -> debug,
  "impact / 影響" -> impact, "追加したい" -> prepare, anything else -> search).
- **Signals**: E exact (URI, path, qualname, name), L FTS5 trigram over per-node unit texts
  (signature, relations, changed props, a capped body excerpt; 1-2 character words use LIKE),
  D embeddings, G graph neighbours of the best seeds, H git changes / recorded errors /
  past useful labels. Weights per intent live in `config.json` (`weights.<intent>`).
- **Embeddings** are on by default and required: EIC runs its own llama.cpp `llama-server`
  (Vulkan build first, the CPU build if that fails) with Qwen3-Embedding-0.6B on a free
  localhost port, starts it when `init`, `update` or `query` needs it, reuses it across
  commands (`runtime/server.json`) and stops it after 30 idle minutes (`idle_minutes`). If the
  model cannot be fetched, started or reached, `init` / `update` / `query` / `remap` stop with
  `E-EMBED` (exit 7); `--no-embed` runs that one command without embeddings, and
  `"embedding": {"enabled": false}` in `.eic/config.json` turns them off for the project
  (`eic status` warns). Ollama stays available as an option:
  `"embedding": {"backend": "ollama", "model": "qwen3-embedding:0.6b"}`.
  Vectors are built during `update` only for units whose text changed, query vectors are cached
  in `.eic/cache/qvec.sqlite`, and a query that an exact identifier answers never calls the
  model. `ROUTE` ends with `semantic:on`, `off` (`--no-embed` or disabled) or `skipped`.
- **Levels**: L0 overview (engine, subsystems, scenes, freshness), L1 nodes with confidence and
  evidence (default), L2 adds signatures, overridden props, wiring and related errors. No level
  prints source lines; use `eic read` for L3.

## Feedback, benchmark and tuning

- Every command writes one `query_logs` row (intent, route, returned node ids, latency; never the
  query text or source). Automatically observed per `--session`: L3 promotion (a returned node
  later opened by `read`), retries (another query within 60 s) and error convergence (fewer
  errors after a `debug` query). `eic feedback` adds explicit useful / failed labels, which also
  feed the history signal.
- A suite is JSONL: `{"id", "text", "intent"?, "expected": [uri...], "category"}` (default
  `.eic/bench.jsonl`; `tests/bench/unity_min.jsonl` is an example). `bench` reports success
  rate, approximate tokens (4 ASCII characters or 1 non-ASCII character = 1), searches, retries,
  latency and index time; C is `skipped` when embeddings cannot be reached.
- `tune` needs `pip install -e ".[learn]"` (scikit-learn) for `logreg` / `gbdt`; `grid` needs
  nothing. `--apply` updates `weights` in `config.json` only when no task that succeeded before
  fails and the success rate does not drop.

## Errors

Unity: copy `plugins/unity/Editor/EicErrorExporter.cs` into any `Editor/` folder of the project.
It appends compile errors and runtime errors, exceptions, asserts and warnings to
`.eic/errors.jsonl` (only when `.eic/` exists). EIC groups them by kind and a normalised
message and stack (numbers, addresses, GUIDs and line numbers masked), links each group to the
method or file it points at, and stores it as a `kind=error` node, so `query`, L2 and the
history signal see it. A changed `errors.jsonl` makes the index stale like a changed source file.

Roblox: run `eic inbox-serve`; the Studio plugin `plugins/roblox/EicPlugin.server.luau` posts
output errors to it. Unreal: errors are read from `Saved/Logs/<Project>.log` (Blueprint compile
errors, `Error:` lines, "Accessed None" script warnings with their call stack, MSVC/clang
errors); a `/Game/...` path in the text links the error to that asset.

## Engines

- **Roblox** (`*.project.json` or `*.rbxlx`): the Rojo tree and `$path` mounts give the instance
  hierarchy (`roblox://place/game::ReplicatedStorage/Remotes/DamageEvent`); `*.meta.json`
  properties and attributes belong to their script; Luau functions, `require` (IMPORTS) and
  RemoteEvent/BindableEvent `:Connect` / `:Fire*` (BINDS_EVENT: a static path is `likely`, a
  `WaitForChild("…")` string is `dynamic_suspect`). Adding or removing a file re-reads the tree.
- **Unreal** (`*.uproject`): UE reflection macros are blanked (line numbers kept) before
  tree-sitter-cpp; `UCLASS`/`USTRUCT` types, `UFUNCTION`s, `UPROPERTY` fields, delegates,
  method definitions and calls, project `#include`s, and `TEXT("/Game/…")` asset paths
  (REFS_ASSET, `dynamic_suspect`). `.uasset`/`.umap` are `unindexed` until the editor plugin
  `plugins/unreal/EicExporter` (OnPackageSaved hook, `-run=EicExport` commandlet) exports
  Blueprint graphs, AssetRegistry dependencies, CDO overrides and level actors.

### Inbox

Editor plugins write GraphDelta lines to `.eic/inbox/*.jsonl` (one unit per line, see
[docs/spec/P2-P6.md](docs/spec/P2-P6.md)). They are applied on the next update or query, after the project files (a node a
file already defines is kept from the file), then moved to `inbox/done/` and replayed after a
full rebuild. A record with `"deleted": true` removes its unit.

## Patches (`eic patch`)

```json
{"target_uri": "unity://scene/Assets/Scenes/Main.unity::Canvas/HUD/HealthBar",
 "expected_hash": "sha256:<from the dry run>",
 "operations": [{"op": "set_prop", "component": "HealthBar", "key": "maxValue", "value": 150}]}
```

- Unity: `set_prop` (a one-line top-level field of a component in a scene, prefab or asset)
  and `bind_event` (`{"op": "bind_event", "component": "Button", "source": "m_OnClick",
  "target_uri": "<method URI>"}` appends a void persistent call; `target_component` picks the
  receiving component when there are several). Prefab-instance overrides are not patched.
- Roblox: `set_prop` / `set_attribute` on the JSON that defines the instance: the script's
  `*.meta.json` (created if missing), a `*.model.json` node, or the project tree
  (`$properties` / `$attributes`). `.rbxlx` and Studio-exported instances are not patched.
- Unreal: not supported (exit 5).

The dry run (default) prints the diff, the dependents of the target and `expected_hash` (the
SHA-256 of the file that defines the target, also accepted: the node's `content_hash`).
`--apply` needs that hash and refuses with exit 6 when the file changed meanwhile. It checks
the new text's syntax, saves the old files to `.eic/backups/<time>/`, writes, updates the
index, and rolls back (exit 6) if the target disappeared or unresolved references increased.

## Files created in the project

`<project>/.eic/`: `index.db`, `config.json` (exclude patterns, embedding and weight
settings), `inbox/`, `logs/eic.log`, `cache/` (query vectors), `backups/` (patch snapshots), and a
`.gitignore`. EIC changes project files only through `eic patch --apply`, and the AGENTS.md
line only through `eic agents-md` and `eic reset`.

## Development

```powershell
pip install -e ".[dev,learn]"
ruff check src tests
mypy
pytest -q
```

Test data lives in `tests/fixtures/unity_min/` (a tiny Unity-like project). Tests use a fake
embedding backend; `tests/test_llama.py` also runs the real llama-server when `eic model pull`
has installed it (skipped otherwise).

## License

MIT
