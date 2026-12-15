# Engine Intelligence Core（EIC）P2〜P6 仕様書
作成：2026-12-15（/code）　状態：実装済み（P2〜P6、2026-12-15）

要件定義：[engine_intelligence_core.md](engine_intelligence_core.md)（全体 P0〜P6）。P0+P1 は [SPEC.md](SPEC.md)（実装済み・コミット ec4cc46）。本書は **P2〜P6** の範囲と決定事項を定める。要件定義と SPEC.md の決定は本書でも有効で、本書は範囲と実装上の決定を足す。

## 目的と完成の基準
- 目的：P1 の Unity グラフの上に、自然文・エラー起点の統合検索（`query`・`errors`）、順位付けと L0〜L3 の段階圧縮、ログに基づくオフライン重み調整、Roblox・Unreal への対応、安全な構造化パッチを足し、要件定義の全フェーズを揃える。
- 完成の基準（フェーズごと。各フェーズの最後に pytest・ruff・mypy が通った状態でコミットする）：
  1. **P2**：FTS5（trigram）索引と Embedding キャッシュが `update` で差分更新される。Embedding 無効・Ollama 停止でも `query` が動き、`ROUTE` に `semantic:off`／`semantic:unavailable` と出る。識別子の完全一致で解決したクエリでは Embedding を呼ばない（テストで呼び出し回数 0 を確認）。`qwen3-embedding:0.6b` で実機の意味検索を1回確かめる。
  2. **P3**：`query`（`--intent`・`--level L0|L1|L2`）と `errors --dedup` が要件 §6.2 の標準形式（`--json` でも）で、確実度と未解決・未解析を区別して出す。L0〜L2 の出力に原文の行を含めない（テストで確認）。
  3. **P4**：`feedback` が `query_logs` に記録され、L3 昇格率・リトライ・エラー収束が集計できる。`bench` が A/B/C の3構成でトークン数（近似）・成功率・検索回数・リトライ・遅延・索引時間を出す。`tune` がグリッドサーチ／ロジスティック回帰／GBDT で重みを作り、回帰テストを通ったときだけ `config.json` に反映する（劣化する重みを拒否するテストあり）。
  4. **P5**：Roblox（Rojo）と Unreal の最小 fixture に対し、`init`・`status`・`update`・`query`・`scene-map`・`inspect`・`wiring`・`impact`・`read`・`errors` が Unity と同じ形式で動く。エディタプラグイン（Unity Editor スクリプト・Roblox Studio プラグイン・UE プラグイン）のソースが揃い、プラグインが出す形式の JSONL を fixture にして取り込みテストが通る（エンジン上の動作は未検証と明記）。
  5. **P6**：`patch --dry-run` が差分と影響範囲を出す。`expected_hash` 不一致で拒否、適用後の索引自動更新、検証失敗時のロールバックが Unity・Roblox でテストを通る。Unreal は「未対応」を返す。

## 環境
- 言語・バージョン：Python 3.12（既存どおり）。開発はグローバルの Python に `pip install -e .`（.venv は作らない。既存どおり）
- 依存（追加）：
  - 必須：`tree-sitter-luau>=1.2`、`tree-sitter-cpp>=0.23`（導入済み）
  - 任意 `[learn]`：`scikit-learn`（ロジスティック回帰・GBDT）。無ければ `tune` はグリッドサーチだけで動く
  - Embedding は Ollama の HTTP API を標準ライブラリ（`urllib`）で呼ぶ。追加の Python 依存なし
- 外部：Ollama（`http://localhost:11434`、既定モデル `qwen3-embedding:0.6b`、約 640MB を実装時に `ollama pull`）
- エディタプラグインの言語：Unity は C#（Editor スクリプト）、Roblox は Luau、Unreal は C++（UE5 のエディタモジュール）
- git：フェーズごとにコミット（master のまま、push しない）

## フォルダ構成（既存を踏襲して追加。★が新規）
```text
src/eic/
├─ cli.py                    # query/errors/feedback/bench/tune/patch/inbox-serve を実装に差し替え
├─ indexer.py                # update の後段に FTS・Embedding の差分更新と inbox 取り込みを追加
├─ store/schema.py           # SCHEMA_VERSION=2：nodes_fts（FTS5 trigram）を追加。版違いは自動で全再構築
├─ search/ ★
│  ├─ units.py               # 意味単位テキスト（要件 §5.3：コード・シーン・Blueprint・アセット・エラー）
│  ├─ fts.py                 # FTS5 の差分更新と検索（L 信号）
│  ├─ embed.py               # Embedding バックエンド抽象（ollama・テスト用 fake）、ベクトル保存、クエリキャッシュ（D 信号）
│  ├─ router.py              # intent の推定と経路の選択（要件 §5.2）
│  ├─ score.py               # E/L/D/G/H と重み、順位付け
│  └─ context.py             # L0〜L3 の段階圧縮・重複除去・標準形式への整形
├─ errors.py ★               # エラーの正規化と重複圧縮（要件 §6.3）
├─ learn/ ★
│  ├─ feedback.py            # 明示フィードバックと自動観測（L3 昇格・リトライ・エラー収束）
│  ├─ bench.py               # A/B/C ベンチマーク
│  └─ tune.py                # 重み調整（grid / logreg / gbdt）と回帰検証
├─ patch/ ★
│  ├─ spec.py                # 構造化パッチ JSON の検証
│  └─ runner.py              # dry-run・楽観的ロック・バックアップ・ロールバック・索引更新
├─ inbox.py ★                # .eic/inbox/*.jsonl の GraphDelta 取り込み（全エンジン共通）
└─ adapters/
   ├─ unity/ （errors.py ★：errors.jsonl の読み取り、patch.py ★：YAML の set_prop・bind_event）
   ├─ roblox/ ★              # adapter.py・rojo.py（project.json）・luau.py（tree-sitter-luau）・rbxlx.py（XML）・patch.py
   └─ unreal/ ★              # adapter.py・cpp.py（tree-sitter-cpp と UCLASS/UFUNCTION マクロ）・uproject.py・logs.py
plugins/ ★
├─ unity/Editor/EicErrorExporter.cs            # コンパイル・実行時エラーを .eic/errors.jsonl へ
├─ roblox/EicPlugin.server.luau                # 保存時に階層・属性・RemoteEvent 配線を eic inbox-serve へ送る
└─ unreal/EicExporter/                         # .uplugin・エディタモジュール（OnPackageSaved）・Commandlet
tests/
├─ fixtures/unity_min/（既存）・roblox_min/ ★（Rojo）・unreal_min/ ★（.uproject・Source・inbox 例）
├─ bench/unity_min.jsonl ★ など                 # 評価タスクセット（各エンジン）
└─ test_fts.py・test_embed.py・test_router.py・test_score.py・test_context.py・test_errors.py・
   test_feedback.py・test_bench.py・test_tune.py・test_inbox.py・test_roblox_*.py・test_unreal_*.py・test_patch_*.py ★
```

## 機能
| # | 機能 | フェーズ | 備考 |
|---|---|---|---|
| 1 | FTS5 索引 | P2 | `nodes_fts(uri, name, unit_text)`、tokenizer は trigram（日本語・識別子の部分一致のため）。3文字未満の語は LIKE で補う |
| 2 | 意味単位テキスト | P2 | 要件 §5.3 の単位。`content_hash` が同じなら作り直さない |
| 3 | Embedding（オプトイン） | P2 | `config.embedding.enabled`（既定 false）、`--no-embed` で無効。ベクトルは float32 の BLOB。類似度は numpy があれば numpy、無ければ純 Python。クエリベクトルは `.eic/cache/qvec.sqlite` に保存 |
| 4 | 適応型ルーター | P2 | `--intent` 優先。無ければ字句の規則で推定（URI→inspect、識別子1語→locate、エラー語・スタックトレース→debug、「影響・変更したら・impact」→impact、「変更前・追加したい」→prepare、その他→search）。E=1.0 の候補があれば D を省く |
| 5 | スコアと順位付け | P3 | 要件 §5.1。重みは `config.weights.<intent>`（初期値は固定規則）。G はシードからの距離・エッジ種別・確実度、H は git 変更・直近エラー・過去の有用ラベル |
| 6 | L0〜L3 と標準形式 | P3 | L0：エンジン・サブシステム・シーン一覧・鮮度。L1：ノード・エッジ・確実度。L2：シグネチャ・props 差分・配線・圧縮済みエラー。L3 は `read` だけ |
| 7 | `query <text> [--intent] [--level]` | P2〜P3 | 既定 `--level L1` |
| 8 | `errors [--dedup]` | P3 | 種別＋正規化スタック（数値・アドレス・行番号を伏せる）で集約し、count・初回・最終・関連 URI を付ける。エラーは `kind=error` のノードとして保存 |
| 9 | `feedback --session <id> --useful <uri...> [--failed]` | P4 | 自動観測：同じセッションで `query` の後に `read`／`patch` した候補＝L3 昇格、60 秒以内の再 `query`＝リトライ、`debug` 後の `errors` 件数の減少＝エラー収束 |
| 10 | `bench [--suite <path>] [--config A,B,C]` | P4 | 下の「ベンチマークの決め方」 |
| 11 | `tune [--suite] [--method grid\|logreg\|gbdt] [--apply]` ★新コマンド | P4 | 要件 §8.2 の「オフラインコマンド」。`--apply` でも回帰テストに通らなければ反映しない |
| 12 | inbox 取り込み | P5 | `.eic/inbox/*.jsonl`（1行1 GraphDelta 単位）を `update`／問い合わせ前チェックで取り込み、済んだものは `inbox/done/` へ移す |
| 13 | Roblox アダプタ | P5 | `default.project.json`（Rojo）か `*.rbxlx` で検出。Rojo ツリー→インスタンス階層、Luau→関数・`require`（IMPORTS）、`RemoteEvent` の `:Connect`／`:FireServer` と `WaitForChild("…")`→BINDS_EVENT（名前一致は likely、文字列は dynamic_suspect） |
| 14 | `eic inbox-serve [--port 7781]` ★新コマンド | P5 | Roblox Studio プラグインはファイルに書けないため、localhost の HTTP で JSONL を受けて inbox に書く |
| 15 | Unreal アダプタ | P5 | `*.uproject` で検出。C++ の `UCLASS`・`USTRUCT`・`UFUNCTION`・`UPROPERTY`、継承、呼び出し、`#include`、`LoadObject(TEXT("/Game/…"))` 等の文字列参照＝dynamic_suspect。`.uasset`・`.umap` は inbox の差分が無ければ `unindexed`。エラーは `Saved/Logs/*.log` から読む |
| 16 | エディタプラグイン | P5 | Unity：`EicErrorExporter.cs`。Roblox：Studio プラグイン（保存時に送信）。UE：`OnPackageSaved` フックと `EicExport` Commandlet（Blueprint グラフ・AssetRegistry 依存・CDO 差分） |
| 17 | `patch <file\|json> [--dry-run] [--apply]` | P6 | 要件 §9。操作：`set_prop`・`bind_event`（Unity）、`set_prop`・`set_attribute`（Roblox の `*.meta.json`・`*.model.json`・`project.json`）。Unreal は「未対応」（終了コード 5） |

## 入力・出力
- 入力：P1 に加え、Rojo プロジェクト（`default.project.json`・`.luau`/`.lua`・`*.meta.json`・`*.model.json`・`*.rbxlx`）、Unreal プロジェクト（`.uproject`・`Source/**/*.h|.cpp`・`Content/**/*.uasset|.umap`・`Saved/Logs/*.log`）、`.eic/inbox/*.jsonl`、`.eic/errors.jsonl`。
- 出力：要件 §6.2 の標準形式と `--json`。`bench`・`tune` は表形式のテキスト（`--json` で JSON）。
- 生成物（追加）：`.eic/cache/`（クエリベクトル）、`.eic/backups/<時刻>/`（パッチ前のスナップショット）、`.eic/inbox/done/`。`.eic/.gitignore` に `cache/`・`backups/` を足す。
- 終了コード（追加）：6 パッチ拒否（ハッシュ不一致・検証失敗でロールバック済み）。ほかは SPEC.md のとおり（未対応の操作は 5）。

### inbox の GraphDelta JSONL（全エンジン共通）
1行が1単位：`{"unit": "<source_path>", "content_hash": "...", "nodes": [...], "edges": [...], "props": [...], "deleted": false}`。nodes・edges・props の項目は `adapters/base.py` の `NodeSpec`・`EdgeSpec`・`PropSpec` と同じ名前。エッジの参照先は URI で書き、解決は `graph/resolve.py` が行う。

### ベンチマークの決め方
- タスクセット：JSONL。1行 `{"id", "text", "intent"?, "expected": ["<uri>"...], "category": "locate|debug|impact|search|…"}`。fixture ごとに 20 問以上（要件 §11.1）。
- 構成 A：`text` の語で grep し、当たったファイルを全文読んだと見なす（ファイル数の上限 10）。成功＝期待 URI のファイルが読んだ中にある。
- 構成 B：`query --no-embed` の出力。成功＝期待 URI が上位 `--limit` 件にある。足りなければ L2 に上げて1回リトライとして数える。
- 構成 C：B ＋ Embedding ＋ 学習済み重み。Embedding が使えないときは C を「skipped」と出す。
- トークン数：文字数からの近似（ASCII 4 文字＝1、非 ASCII 1 文字＝1）。出力にそう明記する。

## 検証の方針
- 方法：実行とテスト（pytest）　時期：モジュールを作るたび　使うツール：quiet_run.py（pytest）／lint_check.py（ruff・mypy・制御文字）
- Embedding の単体テストは fake バックエンド（文字 n-gram のハッシュから決まったベクトルを作る）で通す。Ollama の実機確認は `EIC_OLLAMA_TEST=1` のときだけ動くテストにし、実装時に1回だけ実行して結果を記録する。
- エディタプラグイン（C#・Luau・C++）はエンジンが無いため、機械的な確認は「構文の目視（checker）」と「プラグインが出す JSONL と同じ形の fixture の取り込みテスト」に限る。Luau は tree-sitter-luau で構文エラーが無いことだけ確かめる。
- フェーズの終わりごとに checker で `git diff` を確認してからコミットする。

## 成果物チェックリスト
| 成果物 | フェーズ | 担当 | 確かめ方 | 済 |
|---|---|---|---|---|
| schema v2（nodes_fts）と自動再構築 | P2 | main | test_fts.py || ✓ |
| 意味単位テキスト・FTS 差分更新 | P2 | main | test_fts.py || ✓ |
| Embedding（fake・ollama）・キャッシュ・省略規則 | P2 | main | test_embed.py || ✓ |
| qwen3-embedding の実機確認 | P2 | main | `EIC_OLLAMA_TEST=1` の pytest || ✓ |
| ルーター | P2 | main | test_router.py || ✓ |
| スコアと順位付け | P3 | main | test_score.py || ✓ |
| L0〜L3・標準形式・`query` | P3 | main | test_context.py・test_cli_e2e.py || ✓ |
| エラー正規化・`errors --dedup`・Unity Editor スクリプト | P3 | main | test_errors.py || ✓ |
| feedback・自動観測 | P4 | main | test_feedback.py || ✓ |
| bench（A/B/C）・評価タスクセット | P4 | main | test_bench.py || ✓ |
| tune（grid・logreg・gbdt）・回帰検証 | P4 | main | test_tune.py || ✓ |
| inbox 取り込み・`inbox-serve` | P5 | main | test_inbox.py || ✓ |
| Roblox アダプタ・fixture | P5 | main | test_roblox_*.py || ✓ |
| Unreal アダプタ・fixture | P5 | main | test_unreal_*.py || ✓ |
| エディタプラグイン 3種 | P5 | main | checker の目視・Luau 構文 || ✓ |
| パッチ仕様・dry-run・ロック・ロールバック（Unity・Roblox） | P6 | main | test_patch_*.py || ✓ |
| README・CHANGELOG（フェーズごと） | 各 | main | 目視 || ✓ |
| CI に `[learn]` を入れる | P4 | main | lint_check config || ✓ |
| lint・型 | 各 | main | lint_check.py || ✓ |
| checker・フェーズごとのコミット | 各 | checker/main | `git diff`・`git log` || ✓ |

## 独自の仮定
- 仕様書は既存の SPEC.md（P0+P1）を上書きせず、本書を別ファイルにした（P0+P1 の記録を残すため）。
- 既定の Embedding モデルは `qwen3-embedding:0.6b`（日本語の問い合わせに強く、小さいため）。config で切り替えられる。
- 類似度計算は numpy を必須にしない（Embedding はオプトインのため）。
- Roblox Studio プラグインはローカルファイルに書けないので、要件の「`.eic/inbox/` へ書き出す」を「`eic inbox-serve` に HTTP で送り、それが inbox に書く」に置き換える。
- `tune` は要件 §8.2 の「オフラインコマンド」に当たる新コマンドとして足す。
- 回帰検証の合格条件：既存の成功タスクが1つも失敗に変わらず、成功率が下がらないこと。
- エラー収束の判定は「同じセッションで `debug` の `query` の後に取った `errors` の件数が、前回より減ったか」とする。
- 問い合わせ前の更新チェックは inbox の新しいファイルも見る（既存の `stat` に追加）。
- 命名・内部の関数の分け方・エラー文言は慣例で決める。出力は色なしの素のテキスト（既存どおり）。

- （実装時）D の省略は「E=1.0 があり、かつ問い合わせが識別子1語か、intent の常用信号に D が無いとき」と解釈した。
- （実装時）`tune` は評価タスクセットで重みを当てはめ、query_logs は H 信号（有用ラベル）にだけ使う。ゲートは実際の `run_query` を新しい重みで流し直して判定する。GBDT の重みは特徴重要度から作る。
- （実装時）`bench` の B・C は索引の一時コピーで動かし、利用者の索引やベクトルを書き換えない。
- （実装時）エラー件数（収束の判定）は現在のエラーファイルだけを数える（Unity エクスポーターはコンパイル開始・再生開始・5MB で `.1` へ回す）。
- （実装時）inbox のノードは `inbox:<unit>` という source_path で保存し、プロジェクトのファイルが定義する URI と重なったものは捨てる（ファイルが優先）。Unreal の `.uasset` の根ノードは `unreal://blueprint/Game/…`（`.umap` は `unreal://level/Game/…`）とする。
- （実装時）`inbox-serve` は 127.0.0.1 だけで待ち受け、Origin ヘッダ付き・Host が localhost 以外・Content-Length なしの要求を断る。
- （実装時）Roblox Studio には保存イベントが無いため、プラグインはツールバーのボタン・編集が落ち着いた数秒後に送る。
- （実装時）`patch` は既定で dry-run。`expected_hash` は対象を定義するファイルの SHA-256（ノードの content_hash も可）で、`--apply` では必須。検証は構文・対象ノードの存続・未解決参照が増えないこと。

## 未決事項
- 実際の Unity・Roblox・Unreal プロジェクトでの性能とプラグインの動作（エンジンが手元に無いため、本実装の範囲外）。

## 変更履歴
- 2026-12-15 作成
- 2026-12-15 実装：P2〜P6 を実装（コミット cbd6f62・e04d283・1f1ed44・9af3980 と P6）。`tune` の不合格は終了コード 6
- 2026-12-15 利用者の依頼で追加：`eic init --engine unity|roblox|unreal` でエンジンを選ぶ。省略時は端末なら対話で選ばせ（自動判定の結果を既定値）、端末でなければ自動判定。選んだ値を `.eic/config.json` の `engine` に保存し、索引のエンジンと食い違えば終了コード 2 で再 init を促す。roblox・unreal は P5 まで終了コード 5
