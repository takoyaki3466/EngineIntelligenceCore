# Engine Intelligence Core (EIC) 仕様書

> 2026-12 追記：Embeddings は v0.2 から既定で有効・必須（EIC 内蔵の llama.cpp `llama-server`＋Qwen3-Embedding-0.6B GGUF、Ollama は任意）。詳細は [../SPEC.md](../SPEC.md)。本書の「オプトイン」「既定 false」「Ollama 標準」は当時の決定として残す。

## 1. 目的とスコープ

### 1.1 目的
Unity / Unreal Engine / Roblox などの構造化ゲームエンジンプロジェクトにおいて、AI コーディングエージェント（Claude Code / Codex 等）の調査・実装・デバッグ時のトークン消費を削減する独立 CLI ツールを提供する。

### 1.2 設計原則
- **CLI ファースト・独立ツール**：MCP の常時ツール定義によるトークン消費を避け、単一 CLI として動作する。
- **読み取り先行・書き込み後付け**：P0〜P5 は読み取り専用（調査・影響分析・デバッグ支援）とし、P6 で安全な構造化書き込みを追加する。
- **安い経路の優先**：すべてのクエリでモデル推論を行わず、字句・構文・グラフ検索で解決できる場合は意味検索を省略する。
- **Embedding（v0.2 から既定で有効）**：EIC が llama.cpp の埋め込みサーバーを自前で取得・起動する。`--no-embed` または `enabled: false` のときは、構造検索・グラフ検索のみで全基本機能が動作する。
- **根拠と確実度の明示**：「解析していない」「見つからない」「存在しない」「動的結線の疑い」を明確に区別して返す。

---

## 2. システムアーキテクチャ

EIC は以下の5層とエンジンアダプタ層で構成する。

```text
[CLI / Agent]
     │
     ▼
1. 入力理解層 (Intent Router)         : タスク種別・意図・制約を特徴量と経路選択へ変換
     │
     ▼
2. 適応型検索層 (Adaptive Retrieval)  : 字句・構文 / 意味ベクトル / 依存グラフ / 履歴から必要経路を実行
     │
     ▼
3. 関連性・依存推定層 (Graph & Rank)  : 限定的なグラフ展開、根拠・確実度付与、スコア順位付け
     │
     ▼
4. コンテキスト最適化層 (Context Opt) : 重複除去、L0〜L3 段階圧縮、標準フォーマット整形
     │
     ▼
5. フィードバック学習層 (Feedback)    : セッションログ記録とオフライン重み・ランカー更新
     │
     ▼
[SQLite Core Store] ◄── [Engine Adapters: Unity / Roblox / Unreal]
```

---

## 3. 共通データモデル（SQLite スキーマ）

プロジェクト直下の `.eic/index.db` に格納する。

### 3.1 テーブル定義

| テーブル | 役割 | カラム |
|---|---|---|
| `nodes` | コード・シーン・コンポーネント・アセット・イベント・エラーの統一ノード | `id` (PK), `engine`, `kind`, `uri` (UNIQUE), `name`, `source_path`, `line_start`, `line_end`, `content_hash`, `attrs_json`, `updated_at` |
| `edges` | 階層・呼び出し・イベント配線・参照・オーバーライドの関係 | `id` (PK), `src_id`, `dst_id`, `rel`, `confidence`, `evidence`, `attrs_json` |
| `props` | デフォルト値から変更されたプロパティ差分のみ保持 | `id` (PK), `node_id`, `prop_key`, `value_text`, `is_override`, `origin_node_id` |
| `chunks_vec` | 意味単位ごとの埋め込みキャッシュ（任意機能） | `node_id` (PK), `unit_text`, `model_id`, `content_hash`, `embedding_blob`, `updated_at` |
| `query_logs` | 適応型ルーティングと P4 評価用の匿名化ログ | `id` (PK), `session_id`, `intent`, `route_used`, `returned_ids_json`, `l3_opened_ids_json`, `retried`, `latency_ms`, `feedback_json`, `created_at` |
| `meta` | 索引バージョン・エンジン情報・最終同期状態 | `key` (PK), `value` |

### 3.2 統一 URI 規約
`{engine}://{domain}/{path}::{qualname}`
- 例（Unity）：`unity://scene/Assets/Scenes/Main.unity::Canvas/HUD/HealthBar`
- 例（Roblox）：`roblox://script/src/ServerScriptService/Combat.luau::ApplyDamage`
- 例（Unreal）：`unreal://bp/Game/Characters/BP_Player.uasset::ReceiveAnyDamage`

### 3.3 列挙値定義
- **`nodes.kind`**：`symbol`, `scene_node`, `component`, `asset`, `signal`, `blueprint_node`, `error`
- **`edges.rel`**：`CONTAINS`, `ATTACHES`, `CALLS`, `IMPORTS`, `BINDS_EVENT`, `REFS_ASSET`, `OVERRIDES`, `INHERITS`
- **`edges.confidence`**：
  - `confirmed`：構文・GUID・シリアライズ済み参照・明示的イベント登録から確定
  - `likely`：一意な名前一致・コンポーネント型一致
  - `guess`：複数候補が存在する名前一致
  - `dynamic_suspect`：文字列参照・リフレクション（`SendMessage`, `FindFirstChild`, 動的デリゲート等）による動的結線の疑い
  - `unindexed`：バイナリ未抽出・パーサー未対応・エディタ未同期
  - `unresolved`：参照先がプロジェクト内にも外部定義にも見つからない

---

## 4. アダプタ契約とエンジン別仕様

### 4.1 `EngineAdapter` インターフェース
```text
# 読み取り契約 (P0〜P5)
detect(project_root) -> EngineInfo | None
scan_changes(since_state) -> ChangeSet
extract(change_set) -> GraphDelta            # nodes / edges / props の追加・更新・削除
read_l3(node_uri, range_hint) -> SourceExcerpt
collect_errors() -> list[NormalizedError]

# 書き込み契約 (P6)
plan_patch(patch_spec) -> PatchPlan          # 差分プレビューと対象 content_hash の検証
apply_patch(patch_plan) -> PatchResult       # 原子的適用とバックアップ作成
verify_patch(patch_result) -> VerifyResult   # 構文・参照整合性チェック
```

### 4.2 エンジン別抽出・同期方式
| エンジン | 対象データ | 抽出・同期方式 |
|---|---|---|
| **Unity** | C# (`.cs`), シーン (`.unity`), Prefab (`.prefab`), ScriptableObject (`.asset`), `.meta` (GUID) | オフライン直接解析（tree-sitter C# + YAML/GUID パーサー）。デフォルト値を間引き、`m_Modifications` 等のオーバーライド差分のみ `props` へ格納。エラー取得のみ軽量 Editor スクリプト経由で `.eic/errors.jsonl` へ出力。 |
| **Roblox** | Luau (`.luau`/`.lua`), `project.json` (Rojo), `.rbxlx` (XML), Studio 内インスタンス | ハイブリッド方式。Rojo 管理下の Luau / JSON / XML はオフライン解析。Studio 内完結の階層・属性・`RemoteEvent` 配線は軽量 Studio Plugin から保存時に `.eic/inbox/` へ `GraphDelta` (JSONL) を書き出し、EIC が取り込む。 |
| **Unreal Engine** | C++ (`.h`/`.cpp`), `.uproject`, `.umap`, `.uasset` (Blueprint / DataAsset) | C++ は tree-sitter でオフライン解析。バイナリアセットと Blueprint グラフ・AssetRegistry 依存・CDO 差分は UE Editor プラグイン（`OnPackageSaved` フック）または Commandlet から `.eic/inbox/` へ `GraphDelta` (JSONL) を出力し、EIC が取り込む。 |

### 4.3 差分更新ルール
- ソースコードは tree-sitter によるインクリメンタル解析を行い、変更された構文範囲（関数・クラス単位）と影響する `edges`・`chunks_vec` のみ再計算する。
- シーン・アセットは各アダプタがファイル単位またはオブジェクト単位で `content_hash` を比較し、変更分のみ `GraphDelta` を生成する。
- 問い合わせ実行前に軽量な更新チェック（`stat` および `.eic/inbox/` 確認）を行い、古い場合のみ差分更新する（`--no-update` で省略可）。

---

## 5. 適応型検索・順位付け仕様

### 5.1 4種の検索信号とスコア計算
各候補 $x$ とクエリ $q$ に対する総合スコア $S(x, q)$ を以下で算出する。

$$
S(x, q) = w_e E(x, q) + w_l L(x, q) + w_s D(x, q) + w_g G(x, q) + w_h H(x, q)
$$

- $E$：識別子・構文・GUID・パスの完全／前方一致度（$[0, 1]$ 正規化）
- $L$：SQLite FTS5 によるキーワード・エラー文字列の関連度（$[0, 1]$ 正規化）
- $D$：埋め込みベクトルのコサイン類似度（Embedding 無効時または省略時は $0$）
- $G$：シード候補からの依存グラフ距離・エッジ種別・確実度に基づく関連度
- $H$：Git 変更履歴・直近エラー発生・過去セッションの有用性に基づく補助スコア
- $w_*$：タスク分類ごとの重み係数（初期値は固定ルール、P4 で評価データ・履歴に基づき調整）

### 5.2 入力理解層と検索経路ルーティング
CLI 引数 `--intent` が指定された場合はそれを優先し、未指定時のみ軽量ヒューリスティックで分類する。

| タスク分類 (`--intent`) | 優先経路（常時実行） | 追加経路（条件付き実行） |
|---|---|---|
| `locate`（クラス・関数検索） | シンボル索引 ($E$) | 参照グラフ ($G$) |
| `inspect`（オブジェクト設定確認） | シーン階層・`props` 索引 ($E$) | L3 原文範囲 |
| `debug`（不具合・エラー原因調査） | エラー索引・FTS5 ($L$) | 呼び出し/配線グラフ ($G$)、意味検索 ($D$) |
| `impact`（変更影響範囲） | 逆依存グラフ ($G$) | 意味的関連候補 ($D$) |
| `search`（自然文で実装箇所探索） | FTS5 ($L$) + 意味検索 ($D$) | 関連グラフの限定展開 ($G$) |
| `prepare`（変更前の構造・制約確認） | 対象構造・オーバーライド・参照 ($E, G$) | 関連テスト・L3 原文 |

### 5.3 意味検索（Embedding）の運用ルール
- **バックエンド抽象化**：既定は EIC 内蔵の llama.cpp（`llama-server`、Qwen3-Embedding-0.6B GGUF）。Ollama ローカル API も設定で選べる。
- **ベクトル化の意味単位**：
  - コード：関数・クラス単位
  - シーン／Prefab：階層パス＋コンポーネント一覧＋変更済みプロパティ名＋イベント配線先を連結した構造化要約テキスト
  - Blueprint：関数グラフ・イベント単位
  - アセット：種別・用途・依存先メタデータ
  - エラー：エラー種別・正規化スタックトレース・発生箇所要約
- **高速化ルール**：
  1. 索引作成・差分更新時にのみベクトル生成し、`content_hash` が一致する単位は再計算しない。
  2. クエリベクトルをローカルキャッシュする。
  3. 識別子完全一致（$E = 1.0$）で解決できるクエリでは意味検索を省略する。

---

## 6. コンテキスト最適化と出力仕様

### 6.1 段階的情報提供（L0〜L3）
- **L0（概要）**：エンジン種別、主要サブシステム、シーン一覧、索引鮮度（`fresh` / `stale` / `unindexed`）。
- **L1（関連構造）**：タスクに関連するノード一覧、依存エッジ、確実度。
- **L2（根拠となる詳細）**：対象シグネチャ、デフォルトから変更されたプロパティ差分、イベント配線、重複圧縮済みエラー。
- **L3（原文）**：根拠確認が必要な場合のみ、`read` コマンドで元ファイルの該当行範囲を取得。

### 6.2 標準出力フォーマット
デフォルトはトークン効率の高い構造化テキスト、`--json` で機械可読 JSON を出力する。

```text
TASK: <問い合わせ内容>
ROUTE: <使用した検索経路 (例: lexical+graph)>

FINDINGS:
- <要約名>: <URI または シンボル>
  source: <path>:<line_start>-<line_end>
  confidence: confirmed | likely | guess | dynamic_suspect | unindexed | unresolved
  evidence: <根拠（例: BINDS_EVENT from Main.unity::Canvas/HUD/HealthBar）>
  overrides: <変更済みプロパティのみ (例: maxValue=100)>

NEXT:
- <未解決項目や次に確認すべきコマンド/対象>

INDEX:
- status: fresh | stale
- unresolved_refs: <件数>
- unindexed_files: <件数>
```

### 6.3 エラーログの重複圧縮
同一のエラー種別・正規化スタックトレースを1エントリに集約し、発生回数（`count`）、初回・最終発生時刻、関連ノード URI を付与して返す。

---

## 7. CLI インターフェース仕様

### 7.1 コマンド一覧
| コマンド | 機能 |
|---|---|
| `eic init <root>` | エンジン自動検出、`.eic/` 生成、初回索引作成 |
| `eic update [--full]` | 差分更新（`--full` で全再構築） |
| `eic status` | 索引鮮度、エンジン別ノード数、未解析・未解決件数、Embedding 状態 |
| `eic query <text> [--intent <type>] [--level L0\|L1\|L2]` | 適応型ルーター経由の統合検索 |
| `eic scene-map [scene] [--depth N]` | シーン・ワールド階層の骨格表示（デフォルト部品折りたたみ） |
| `eic inspect <uri>` | ノード構成・オーバーライド値・アタッチ済みコンポーネント表示（L2） |
| `eic wiring <target>` | コード ↔ シーン・UI・Blueprint・イベント間の結線を双方向追跡 |
| `eic impact <target... \| --git> [--depth N]` | 逆依存グラフによる影響ファイル・シーン・Prefab・テストの特定 |
| `eic read <uri> [--lines A:B]` | 根拠確認用の L3 原文範囲取得 |
| `eic errors [--dedup]` | 重複圧縮されたコンパイル・実行時エラー一覧 |
| `eic feedback --session <id> --useful <uri...> [--failed]` | セッション結果の明示的フィードバック記録 |
| `eic bench [--suite <path>]` | A/B/C 3構成のトークン数・精度・遅延ベンチマーク実行 |
| `eic patch <patch_file\|json> [--dry-run] [--apply]` | （P6）構造化パッチの検証・適用 |

共通オプション：`--root <path>`, `--json`, `--limit <N>`（既定 20）, `--no-update`, `--no-embed`, `--session <id>`。

### 7.2 導入先に生成するファイル
`<project_root>/.eic/` に以下を配置する（対象プロジェクトの `.gitignore` 等は自動変更しない）。
- `index.db`：SQLite 索引
- `config.json`：除外パターン、Embedding バックエンド設定、検索重み設定
- `inbox/`：エディタプラグインからの `GraphDelta` 受け渡しディレクトリ
- `.gitignore`：`index.db`・`inbox/`・ログを無視する設定

---

## 8. フィードバック収集と軽量学習仕様（P4）

### 8.1 自動観測する代理指標
`query_logs` に以下を記録する（生のソースコードや機密値は保存しない）。
- 選択した経路、返却候補 ID、実行時間
- **L3 昇格率**：L1/L2 提示後にエージェントが `read` または編集へ進んだ候補の割合
- **リトライ発生**：同一セッション内での連続再検索の有無
- **エラー収束**：`debug` クエリ後のエラー件数減少
- **明示フィードバック**：`eic feedback` による有用・失敗ラベル

### 8.2 オフライン改善と回帰検証
- 会話ごとの自動再学習は行わない。蓄積ログと評価タスクセットを用い、オフラインコマンドで重み $w_*$ の調整（グリッドサーチ／ロジスティック回帰／軽量 GBDT）を実行する。
- 新しい重み・ランカーの適用前に、代表タスクセットでの回帰テストを実行し、既存成功タスクの劣化がない場合のみ `config.json` を更新する。

---

## 9. 書き込み・パッチ適用仕様（P6）

### 9.1 構造化パッチ形式
巨大ファイルを直接編集させず、ノード URI ベースの短い構造化パッチで変更を指示する。

```json
{
  "target_uri": "unity://scene/Assets/Scenes/Main.unity::Player",
  "expected_hash": "sha256:...",
  "operations": [
    { "op": "set_prop", "component": "PlayerController", "key": "MoveSpeed", "value": 8.5 },
    { "op": "bind_event", "source": "OnDeath", "target_uri": "unity://script/...::ShowGameOver" }
  ]
}
```

### 9.2 安全性要件
- **楽観的ロック**：`expected_hash` が現在のファイル／ノードの `content_hash` と一致しない場合は適用を拒否する。
- **Dry-run 必須**：`--dry-run` で変更差分と影響範囲を事前確認できる。
- **ロールバック**：適用前に `.eic/backups/` へ対象のスナップショットを保存し、検証（構文・参照整合性）失敗時は自動復元する。

---

## 10. 実装フェーズ（P0〜P6）と完了条件

| フェーズ | 実装内容 | 完了条件（受け入れ基準） |
|---|---|---|
| **P0** | 共通データモデル（SQLite）、`EngineAdapter` 契約、CLI 骨格、ログ基盤 | `init`/`status`/`update` が動作し、ダミーアダプタで `nodes`/`edges`/`props` の CRUD と差分更新が通る。 |
| **P1** | 縦串実装：コード解析（tree-sitter）＋最初の1エンジン（Unity または Roblox/Rojo）のシーン・配線抽出、依存グラフ、差分更新 | コード・シーン階層・イベント配線が1つの SQLite グラフで結線され、`scene-map`/`inspect`/`wiring`/`impact`/`read` が `confirmed` 等の根拠つきで動作する。 |
| **P2** | FTS5 字句検索、オプトイン Embedding（Ollama 等）、意味単位キャッシュ、適応型ルーター | Embedding 無効環境でも動作し、有効時は自然文クエリで意味検索＋グラフ展開が機能する。完全一致クエリで Embedding が省略される。 |
| **P3** | スコアリング順位付け、L0〜L3 コンテキスト最適化、標準フォーマット出力、エラー重複圧縮 | `query` と `errors --dedup` が標準形式で根拠・確実度・未解決を区別して出力し、L0〜L2 で不要な原文を含めない。 |
| **P4** | セッションログ集計、代理指標算出、オフライン重み調整・軽量ランカー、回帰検証 | `bench` と評価タスクセットで重み最適化が実行でき、回帰テストを通過した設定のみ反映される。 |
| **P5** | 残りエンジン（Unity / Roblox / Unreal Engine）のアダプタおよび `.eic/inbox/` エディタ連携プラグイン実装 | 3エンジンすべてで P1〜P3 の全読み取りコマンドが統一インターフェースで動作する。 |
| **P6** | 構造化パッチ仕様、`plan_patch`/`apply_patch`/`verify_patch`、楽観的ロック、ロールバック | `--dry-run` 検証、ハッシュ不一致時の拒否、適用後の索引自動更新、失敗時ロールバックが全テストを通過する。 |

---

## 11. ベンチマーク・評価仕様

### 11.1 比較構成
同一の評価タスクセット（調査・不具合原因特定・影響範囲分析を含む 20〜50 問）に対し、以下3構成を比較する。
- **構成 A（ベースライン）**：通常のファイル検索（grep/glob）＋原文読み込み
- **構成 B（構造索引）**：EIC の字句・構文・依存グラフ・差分更新のみ（`--no-embed`）
- **構成 C（適応型フル）**：構成 B ＋ 意味検索 ＋ 適応型ルーティング ＋ 学習済み重み

### 11.2 測定指標と採用基準
- **測定指標**：総トークン数（入力＋出力）、タスク成功率、検索回数、再調査（リトライ）回数、クエリ遅延時間、索引作成時間。
- **採用判断**：
  - 構成 B は構成 A に対し、タスク成功率を維持したまま総トークン数を大幅に削減すること（初期検証目標：30% 以上削減）。
  - 構成 C は構成 B に対し、自然文クエリや不具合調査での成功率または再調査回数を改善し、かつ全体の平均遅延を悪化させない範囲（必要なタスク分類のみ）で有効化する。