# PROGRESS

## 引き継ぎ
### 決定事項
- P0〜P6 すべて実装・コミット済み（master、push していない）。P0+P1 は SPEC.md、P2〜P6 は SPEC_P2-P6.md（状態「実装済み」、チェックリストに印、独自の仮定と変更履歴を追記）
- エンジンは `eic init --engine unity|roblox|unreal` で選び `.eic/config.json` に保存（省略時は端末で対話、既定は自動判定）
- Embedding は qwen3-embedding:0.6b（Ollama、オプトイン）。tree-sitter-luau・tree-sitter-cpp は必須依存、scikit-learn は `[learn]`
- .venv は作らずグローバル Python 3.12 に `pip install -e .` 済み
### 変更済みファイル
- コミット：cbd6f62（P2）・cc1f55f（init のエンジン選択）・e04d283（P3）・1f1ed44（P4）・9af3980（P5）・5ab4d93（P6）
- 今回のコミット：PROGRESS.md・AGENTS.md（Directory Map 更新）
### 残タスク
- CI は push 後に未実行（windows-latest で ruff・mypy・pytest、`[dev,learn]`）
- エディタプラグイン（plugins/unity・roblox・unreal）は実エンジンで未確認。C++ は未コンパイル、Luau は構文チェックのみ
- 実プロジェクトでの性能測定（SPEC 未決事項）。Roblox・Unreal 用のベンチタスクセットは未作成（任意）
- checker の低指摘で未対応：
  - inbox の URI が後からアダプタ側に移ると、inbox 側の古いエッジが次の再エクスポートまで残る
  - Unity の `bind_event` は void モードだけ
  - Roblox の `$path` マウント由来の Folder は patch 不可
  - read がルート内のバイナリも読める
  - JSON の candidates が文字列
### 次の最初のアクション
- push と CI の確認（利用者の判断）。次に、実 Unity・Roblox・Unreal プロジェクトでの動作確認（プラグインの導入手順は README）

## 作業記録
- 2026-12-15 P0+P1 実装。pytest 41 件・ruff・mypy・制御文字すべて合格。checker 指摘（中1・低4）を修正
- 2026-12-15 P2〜P6 の聞き取り完了。範囲 P2〜P6 全部、Embedding は qwen3-embedding 実機確認、Luau は tree-sitter-luau、P4 は scikit-learn、トークンは近似、P6 は Unity＋Roblox（Unreal は契約のみ）
- 2026-12-15 P2〜P6 実装。pytest 128 件合格・1 件 skip（Ollama 実機テストは EIC_OLLAMA_TEST=1 で別途合格）、ruff・mypy・制御文字合格。各フェーズで checker の指摘を修正してからコミット
