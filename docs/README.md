# EIC documents

| File | What it is | State |
|---|---|---|
| [SPEC.md](SPEC.md) | Embeddings required (bundled llama.cpp), docs in `docs/`, token-savings report | 2026-12-20, v0.2.0 |
| [spec/design.md](spec/design.md) | Overall design and requirements, P0-P6 (formerly `engine_intelligence_core.md`) | reference |
| [spec/P0-P1.md](spec/P0-P1.md) | P0 + P1 spec: data model, CLI, Unity vertical slice (formerly `SPEC.md`) | implemented |
| [spec/P2-P6.md](spec/P2-P6.md) | P2-P6 spec: search, scoring, learning, Roblox/Unreal, patches (formerly `SPEC_P2-P6.md`) | implemented |
| [reports/token_savings.md](reports/token_savings.md) | Token savings measured on a real Unity project, with improvement ideas | report |

Outside this folder: [../README.md](../README.md) / [../README_ja.md](../README_ja.md) (usage),
[../INSTALL_FOR_AGENTS.md](../INSTALL_FOR_AGENTS.md) (install request for agents, including the
model download), [../CHANGELOG.md](../CHANGELOG.md).

The older specs are kept as decided at the time; where a later change replaced a decision
(for example embeddings were opt-in with Ollama before v0.2), a note at their top points here.
