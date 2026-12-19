# EIC Embeddings 必須化（llama.cpp 内蔵）・文書整理・トークン節約レポート 仕様書
作成：2026-12-20（/code）　状態：実装済み（2026-12-20、v0.2.0）

## 目的と完成の基準
- 目的：Embeddings を既定で使える状態にし（llama.cpp の llama-server を EIC が自前で管理）、文書を整理し、
  実プロジェクト（時環崩落）でトークン節約量を測ったレポートを作る。最終的な完成版への改善案も出す。
- 完成の基準：
  1. 新しい `.eic/config.json` の既定が `embedding.enabled=true, backend="llamacpp"`。
  2. `eic model pull` で llama-server（Vulkan 版・CPU 版）と `Qwen3-Embedding-0.6B` GGUF が `EIC_DIR/runtime/`・
     `EIC_DIR/models/` に入り、SHA256 を検証する。`eic init` はそれらが無ければ自動で取得する。
  3. `eic init`・`eic query` がサーバーを必要時に自動起動し、30 分使われなければ自動停止する。`eic embed stop`・
     `eic embed status` がある。
  4. 取得・起動に失敗したら init/query はエラーで止まる（終了コード≠0、対処を表示）。`--no-embed` で明示回避できる。
     `backend="ollama"` は設定で選べる任意の経路として残す。
  5. このPCで実モデルを使ったテストが通り、時環崩落の索引に全ユニットのベクトルが入る。
  6. INSTALL_FOR_AGENTS.md の手順に、モデルの取得と動作確認（`eic model pull`・`eic embed status`）まで含む。
  7. 仕様書類が `docs/` に集約され、古い記述（Embeddings はオプトイン等）・壊れた参照が直っている。
  8. `docs/reports/token_savings_jikan.md` に比較表と PNG の比較図があり、改善案が載っている。

## 環境
- 言語：Python 3.12（既存）。llama.cpp は GitHub ggml-org/llama.cpp のビルド済みリリース（版を固定）。
- 実行環境：Windows 11 x64（AMD Radeon 860M 内蔵、RAM 30GB）。Linux・macOS は CPU 版の資産名だけ対応表に持つ（未検証）。
- 依存ライブラリの方針：追加の pip 依存なし（HTTP は urllib、zip は zipfile）。図は matplotlib（レポート作成スクリプトだけで使用）。

## フォルダ構成（既存を踏襲。★が新規・移動）
```
engine_intelligence_core/
  README.md README_ja.md CHANGELOG.md INSTALL_FOR_AGENTS.md AGENTS.md CLAUDE.md PROGRESS.md
  docs/ ★
    README.md          文書の索引
    SPEC.md            本書
    spec/design.md     旧 engine_intelligence_core.md（全体設計）
    spec/P0-P1.md      旧 SPEC.md
    spec/P2-P6.md      旧 SPEC_P2-P6.md
    reports/token_savings_jikan.md, reports/img/*.png, reports/data/*（タスク・生データ）
  runtime/ ★（.gitignore）llama-server 一式（vulkan/・cpu/）
  models/  ★（.gitignore）GGUF
  src/eic/search/embed.py      LlamaCppBackend を追加、既定を llamacpp に
  src/eic/search/llama.py ★    取得（DL・SHA256・展開）、サーバー起動・再利用・停止、アイドル監視
  src/eic/config.py            既定 enabled=true・backend=llamacpp
  src/eic/indexer.py, cli.py   必須化（失敗で停止）、model/embed サブコマンド
  tests/test_llama.py ★, tests/test_embed_required.py ★
  tools/bench_report.py ★      レポートの図表生成
```

## 機能
| # | 機能 | 最初に作る範囲 | 備考 |
|---|---|---|---|
| 1 | `eic model pull [--variant vulkan|cpu|all]` | ○ | 固定版の資産 URL と SHA256 をコードに持つ。再実行は検証のみ |
| 2 | LlamaCppBackend（`/v1/embeddings` か `/embedding`） | ○ | 起動中のサーバーを pid/port ファイル（`EIC_DIR/runtime/server.json`）で再利用 |
| 3 | サーバー自動起動・30 分アイドル停止・`eic embed stop|status` | ○ | Vulkan で起動失敗・ヘルス不通なら CPU 版で再試行 |
| 4 | 必須化：失敗時エラー停止、`--no-embed` で回避 | ○ | init/update/query。`status` は状態表示のみで止まらない |
| 5 | 既定設定の変更と既存 `.eic` の扱い | ○ | 既存 config で `enabled:false` は尊重し、`status` で警告 |
| 6 | 文書整理（docs/ 集約・記述更新・依頼文更新） | ○ | 依頼文はモデル取得と確認まで |
| 7 | 時環崩落：索引の再作成（Embeddings あり） | ○ | `.eic/` だけ変更 |
| 8 | トークン計測：`eic bench` 30 問×3 方式 ＋ Claude 実測 8 問×2 条件（Sonnet サブエージェント） | ○ | 正答と使用トークンを記録 |
| 9 | レポート（表・PNG 図）と改善案 | ○ | |

## 入力・出力
- サーバー：`127.0.0.1` の空きポート、`--embedding --pooling last -c 8192 -ub 8192`（Qwen3-Embedding の作法）。
- アイドル停止：EIC が利用時刻を `server.json` に書き、起動時に同時に立てる監視プロセス（`python -m eic.search.llama --watch`）が
  30 分（`embedding.idle_minutes`）超でサーバーを止める。
- 失敗時のエラー：`E-EMBED`（取得失敗・起動失敗・応答なし）。メッセージに `eic model pull` / `--no-embed` を示す。

## 検証の方針
- 方法：実行とテスト（pytest・lint_check・時環崩落での実走）。時期：モジュールごと。
- 実バイナリを使うテストは、`runtime/`・`models/` が無ければ skip。
- 使うツール：quiet_run.py（pytest）／lint_check.py（ruff・mypy）

## 成果物チェックリスト
| 成果物 | 担当 | 確かめ方 | 済 |
|---|---|---|---|
| llama.py（取得・起動・停止・監視） | main | pytest・実起動 |✓ |
| LlamaCppBackend と既定変更 | main | pytest |✓ |
| 必須化（init/query 停止・--no-embed） | main | pytest |✓ |
| model/embed サブコマンド | main | `eic --help`・実行 |✓ |
| モデル DL と実モデルテスト | main | `eic model pull`・`eic embed status` |✓ |
| docs/ 集約・README・CHANGELOG・AGENTS 更新 | main | Grep（旧パス参照ゼロ） |✓ |
| INSTALL_FOR_AGENTS.md 更新 | main | 目視 |✓ |
| 時環崩落の索引（ベクトル全件） | main | `eic status` |✓ |
| 計測（bench 30 問・実測 8 問×2） | main＋サブエージェント | 生データ保存 |✓ |
| レポート（表・PNG） | main | 目視 |✓ |
| checker | checker | 差分レビュー | ✓ |

## 独自の仮定
- llama.cpp は固定版（`b13516`）を使う：再現性と SHA256 検証のため。更新はコード内の定数を変える。
- GGUF は HuggingFace `Qwen/Qwen3-Embedding-0.6B-GGUF` の Q8_0：Ollama 版と同等の量子化。
- 既存プロジェクトの `enabled:false` は書き換えない：利用者の明示設定を尊重（時環崩落は今回 true にする）。
- トークン数は bench は既存の文字数推定、実測はサブエージェントの報告する total_tokens。
- 既存テスト（tests/ は .gitignore）は空のものが多いため、新規テストで確かめる。
- コミットはしない（決定）。

## 未決事項
- なし

## 変更履歴
- 2026-12-20 作成
- 2026-12-20 実装。追加の決定：失敗時の終了コードは新設の 7（E-EMBED）。`eic remap` も init と同じく自動取得・`--no-embed` 対応。旧来の「5 分の再試行待ち」は廃止（失敗は即停止）。版を 0.2.0 に上げた。`EIC_HOME` で `runtime/`・`models/` の置き場を変えられる。bench の問題ごとの結果は `tools/bench_report.py` が保存（`eic bench --json` は変えていない）。レポートは日本語（図のラベルも日本語）
- 2026-12-20 checker の指摘 5 件を修正：構造系コマンド（scene-map・inspect・wiring・impact・read・patch）の自動更新は埋め込みなし（ベクトルは query・update で追いつく）。停止は state を先に消し、pid は実行ファイル名を確かめてから kill。ロックは OS のファイルロック。最終利用時刻は `runtime/server.used` の mtime
