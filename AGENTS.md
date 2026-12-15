# Project Map & Operating Rules

## Directory Map
- `src/eic/` : 本体。`cli.py`（コマンド・終了コード）、`indexer.py`（init/update/鮮度確認の流れ）、`store/`（SQLite）、`adapters/`（契約・ダミー・`unity/`・`roblox/`・`unreal/`、各エンジンの `patch.py`）、`graph/`（`resolve.py` 確実度、`query.py` 問い合わせ）、`search/`（FTS5・Embedding・ルーター・スコア・L0〜L2）、`errors.py`（エラー正規化）、`learn/`（feedback・bench・tune）、`inbox.py`・`inbox_server.py`（プラグインの取り込み）、`patch/`（構造化パッチ）、`output.py`（標準形式・JSON）
- `plugins/` : エディタプラグイン（`unity/Editor/EicErrorExporter.cs`、`roblox/EicPlugin.server.luau`、`unreal/EicExporter/`）
- `tests/` : pytest。`fixtures/` に unity_min・roblox_min・unreal_min・inbox・errors、`bench/` に評価タスクセット。`test_cli_e2e.py` は `python -m eic` を subprocess で通す
- `.github/workflows/ci.yml` : windows-latest で ruff・mypy・pytest
- `README.md`・`CHANGELOG.md`・`LICENSE`（MIT）・`pyproject.toml`
- `engine_intelligence_core.md` : 全体の要件定義（P0〜P6）
- `SPEC.md` : 今回の実装範囲（P0+P1 Unity 縦串）の仕様書。予定構成は SPEC.md の「フォルダ構成」
- `SPEC_P2-P6.md` : P2〜P6（検索・順位付け・学習・Roblox/Unreal・パッチ）の仕様書。追加する構成は同書の「フォルダ構成」

## Operating Rules
1. 大きなファイル操作・ログ解析・一括変換は直接読まず、Pythonスクリプトを作成して実行結果の要約のみを確認すること。
2. 変更前に影響範囲を確認し、最小限の差分で修正すること。
3. 完了前に必ずテストまたは動作確認コマンドを実行し、結果を提示すること。
