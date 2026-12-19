# Changelog

## 0.2.1 - 2026-12-20
### Added
- `eic setup`: one step that downloads and verifies the runtime and model, starts
  `llama-server` (Vulkan, then CPU when Vulkan cannot start or embed) and embeds a test
  sentence; prints `ok: embeddings work (... dim ...)` or fails with `E-EMBED`.
- llama-server builds for win-arm64 (Vulkan, CPU), linux-x64 Vulkan and linux-arm64 (Vulkan,
  CPU). An unsupported platform gets an `E-EMBED` naming the supported ones and `--no-embed`.
- Downloads retry (3 tries) and resume an interrupted `.part` file; mirrors through
  `EIC_LLAMA_BASE_URL` and `HF_ENDPOINT`; `--from DIR` (or `EIC_MODEL_SOURCE`) on
  `eic setup` / `eic model pull` installs files downloaded elsewhere. A failed pull lists the
  URLs of every file it needs.
### Changed
- INSTALL_FOR_AGENTS.md asks the user once and then runs to the end, with `eic setup` as the
  embedding step. The READMEs describe only installing through an agent.
- `E-EMBED` hints point to `eic setup`.

## 0.2.0 - 2026-12-20
### Changed
- Embeddings are on by default and required. New default backend `llamacpp`: EIC downloads a
  pinned llama.cpp build (b13516, Vulkan and CPU on Windows) and Qwen3-Embedding-0.6B Q8_0
  (SHA256-checked) into `runtime/` and `models/`, starts `llama-server` on demand, reuses it
  across commands and stops it after 30 idle minutes. A failure stops `init` / `update` /
  `query` / `remap` with `E-EMBED` (exit 7); `--no-embed` skips embeddings for one command.
  An existing `"enabled": false` is kept (and `eic status` warns). Ollama stays as an option.
- Specs moved to `docs/` (`docs/spec/design.md`, `P0-P1.md`, `P2-P6.md`; index `docs/README.md`).
### Added
- `eic model pull [--variant]`, `eic embed status|stop`; `eic init` and `eic remap` fetch the
  runtime when it is missing.
- Structure commands (`scene-map`, `inspect`, `wiring`, `impact`, `read`, `patch`) refresh the
  graph without embeddings; vectors catch up on the next `query` or `update`.
### Removed
- The 5-minute "embedding down" retry pause (failures now stop the command).

## Unreleased (0.1.x)
### Added
- P2: schema v2 (`search_units`, FTS5 trigram `nodes_fts`; an older index is rebuilt
  automatically), semantic unit texts, incremental FTS refresh, opt-in embeddings (Ollama
  `qwen3-embedding:0.6b` by default, fake backend for tests) with vector reuse by content hash
  and a query-vector cache, intent router, `eic query` (E/L/D/G/H signals, L0-L2).
- `eic init --engine unity|roblox|unreal`; without it a terminal asks (detected engine as the
  default). The choice is stored in `.eic/config.json` and checked on every command.
- P3: E/L/D/G/H scoring with per-intent weights, L0-L2 context levels (no source lines),
  error normalisation and de-duplication into `kind=error` nodes, `eic errors [--dedup]`,
  Unity Editor exporter `plugins/unity/Editor/EicErrorExporter.cs`.
- P4: observed proxies in `query_logs` (L3 promotion, retries, error convergence),
  `eic feedback [--summary]`, `eic bench` (A/B/C, approximate tokens), new `eic tune`
  (grid / logistic regression / GBDT, regression gate before `--apply`), optional `[learn]`
  extra, 22-task suite `tests/bench/unity_min.jsonl`.
- P5: inbox ingestion (`.eic/inbox/*.jsonl`, replay from `done/`, files win over exports),
  `eic inbox-serve`; Roblox adapter (Rojo tree, meta/model JSON, Luau via tree-sitter-luau,
  `.rbxlx`, RemoteEvent wiring, Studio error mapping) and Studio plugin; Unreal adapter
  (macro-aware tree-sitter-cpp, asset paths, binary assets unindexed until exported, Saved/Logs
  errors) and the `EicExporter` editor plugin; `scene-map` lists any adapter's scene assets.
- P6: `eic patch` with structured patch JSON (dry run by default: diff, impact, lock hash),
  optimistic lock on `expected_hash`, backups in `.eic/backups/`, syntax and index checks with
  automatic rollback (exit 6); Unity `set_prop` / `bind_event`, Roblox `set_prop` /
  `set_attribute`; Unreal answers "not supported" (exit 5).

## 0.1.0 - 2026-12-15
### Added
- P0: SQLite store (nodes / edges / props / chunks_vec / query_logs / meta), `EngineAdapter`
  contract, dummy adapter, `eic init` / `update [--full]` / `status`, logging to
  `.eic/logs/eic.log` and `query_logs`.
- P1 (Unity): `.meta` GUIDs, Unity YAML scenes and prefabs (hierarchy, components, props
  without defaults, prefab overrides, UnityEvent wiring, asset references), tree-sitter C#
  (types, methods, inheritance, calls, string-based references).
- Reference resolution with `confirmed` / `likely` / `guess` / `dynamic_suspect` /
  `unresolved` (engine APIs marked `external`).
- `eic scene-map` / `inspect` / `wiring` / `impact [--git]` / `read`, text and `--json`.
- `query` / `errors` / `feedback` / `bench` / `patch` registered; exit code 5 until P2-P6.
