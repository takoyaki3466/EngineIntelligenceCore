# Changelog

## Unreleased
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
