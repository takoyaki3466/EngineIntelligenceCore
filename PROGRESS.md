# PROGRESS

## 引き継ぎ
### 決定事項
- P0+P1（Unity 縦串）を実装済み。SPEC.md の状態は「実装済み」、チェックリストに印あり
- pytest はグローバルの Python 3.12 に導入（.venv は作らない）。`pip install -e .` でグローバルに eic を編集可能インストール済み
- SPEC にない実装上の決定は SPEC.md の変更履歴に記録（props.origin_uri 列、indexer.py、derived エッジ、external 扱い）
### 変更済みファイル
- 新規：src/eic/**、tests/**（fixture unity_min 含む）、pyproject.toml、README.md、CHANGELOG.md、LICENSE、.github/workflows/ci.yml
- 更新：AGENTS.md（Directory Map）、SPEC.md（チェックリスト・変更履歴）
### 残タスク
- P0+P1 はコミット済み（ec4cc46）。P2〜P6 の仕様は SPEC_P2-P6.md（承認済み・未着手、fc020f1）
- CI は push 後に未実行（YAML 構文のみ確認）
- checker の低指摘で未対応：read がルート内のバイナリ（.eic/index.db 等）も読める、JSON の candidates が文字列
- 実 Unity プロジェクトでの性能測定（SPEC 未決事項）
### 次の最初のアクション
- 新しいセッションで `/code SPEC_P2-P6.md の続き`。P2 から着手：tree-sitter-luau・scikit-learn の pip と `ollama pull qwen3-embedding:0.6b`（約 640MB）は着手時に範囲とサイズを確認してから。フェーズごとに checker → コミット（push しない）

## 作業記録
- 2026-12-15 P0+P1 実装。pytest 41 件・ruff・mypy・制御文字すべて合格。checker 指摘（中1・低4）を修正
- 2026-12-15 P2〜P6 の聞き取り完了。範囲 P2〜P6 全部、Embedding は qwen3-embedding 実機確認、Luau は tree-sitter-luau、P4 は scikit-learn、トークンは近似、P6 は Unity＋Roblox（Unreal は契約のみ）
