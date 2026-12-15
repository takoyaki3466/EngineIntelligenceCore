# Changelog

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
