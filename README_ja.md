# Engine Intelligence Core (EIC)

ゲームエンジンプロジェクトを単一の SQLite グラフとしてインデックス化するコマンドラインツールです。AI コーディングエージェントがシーンファイル全体を読み込むことなく、構造、結線（wiring）、変更の影響範囲を問い合わせられるようにします。すべての回答には、`confirmed`、`likely`、`guess`、`dynamic_suspect`、`unindexed`、`unresolved` のいずれかの確信度（confidence）が付与されます。

対応エンジン: **Unity**（C#、シーン、プレハブ、GUID）、**Roblox**（Rojo プロジェクト、Luau、`.rbxlx`）、**Unreal**（UE マクロを含む C++、`.uproject`、エディタエクスポート経由のバイナリアセット）。設計と仕様書は [docs/](docs/README.md) にあります（全体計画は [docs/spec/design.md](docs/spec/design.md)、進行中の仕様は [docs/SPEC.md](docs/SPEC.md)）。

## インストール

Python 3.12 以降が必要です。

```powershell
pip install -e ".[dev,learn]"
eic model pull          # llama-server（Vulkan 版・CPU 版）と埋め込みモデル、約 700MB
eic embed status
eic --help
```

`python -m eic` でも同様に動作します。`eic model pull` は固定版の llama.cpp（b13516）をこのフォルダの `runtime/` に、`Qwen3-Embedding-0.6B-Q8_0.gguf` を `models/` に取得し（場所は `EIC_HOME` で変更可）、SHA256 を検証します。無いときは `eic init` が自動で取得します。埋め込みなしで動かすときは各コマンドに `--no-embed` を付けます。

## クイックスタート（Unity）

```powershell
cd C:\path\to\MyUnityProject      # Assets/ と ProjectSettings/ProjectVersion.txt があるディレクトリ
eic init .
eic status
eic scene-map Main --depth 2
eic inspect "unity://scene/Assets/Scenes/Main.unity::Canvas/HUD/HealthBar"
eic wiring GameOverUI
eic impact Assets/Scripts/HealthBar.cs
eic impact --git
eic read PlayerController.ApplyDamage
```

EIC は各クエリの実行前にファイルのタイムスタンプを確認し、変更があればインデックスを更新します（`--no-update` を指定すると更新をスキップし、`status: stale` を報告します）。

## AI エージェントから使う（スキル）

Claude Code・Codex CLI・Gemini CLI 用のスキルを4つ、[skills/](skills/) に同梱しています。

**エージェントに導入させる。** このリポジトリを展開（または clone）し、そのフォルダと
[INSTALL_FOR_AGENTS.md](INSTALL_FOR_AGENTS.md) をエージェントに渡します。例：

> `C:\tools\engine_intelligence_core` のツールを、同梱の INSTALL_FOR_AGENTS.md に従って導入して。

エージェントは Python を確かめて `pip install -e` を実行し、スキルを自分のスキル置き場
（`~/.claude/skills/`・`~/.codex/skills/`・`~/.gemini/skills/`、または Gemini のカスタムコマンド）にコピーして、
作業フォルダの AGENTS.md に EIC の1行を足します。`/update_Engine` を使うなら zip ではなく `git clone` で取得してください。

| スキル | 内容 |
|---|---|
| `/init_EngineCore` | ゲームプロジェクトで、エンジンを判定（判らなければ質問）して `eic init` し、プロジェクトの AGENTS.md に1行足す（`eic agents-md`）。以後エージェントはシーンを読む前に EIC に問い合わせる |
| `/update_Engine` | `eic self-update --check` で GitHub の `pyproject.toml` の版と比べ、新しければ `git pull --ff-only` と `pip install -e` |
| `/remap_EngineCore` | 消す対象を見せて確認してから `eic remap --yes`。索引・クエリログ・フィードバック・キャッシュ・取り込み済み inbox・パッチのバックアップ・学習した重みを消し、保存済みのエンジンで再構築 |
| `/reset_EngineCore` | 消す対象を見せて確認してから `eic reset --yes`。`.eic/` と AGENTS.md の EIC 行を消す |

**手で導入する。** `pip install -e .` のあと、`skills/<名前>/` フォルダをエージェントのスキル置き場
（Claude Code なら `%USERPROFILE%\.claude\skills\`）にコピーします。

ゲームプロジェクトでの使い方の例：

```text
/init_EngineCore                 # プロジェクトごとに1回
eic query "ApplyDamage を呼んでいる所" --json
eic impact --git                 # コミット前に影響範囲を確認
/remap_EngineCore                # 索引や学習した重みがおかしくなったとき
```

## コマンド

| コマンド | 説明 |
|---|---|
| `eic init [path] [--engine unity\|roblox\|unreal]` | エンジンを選択し（ターミナル上で対話的に質問され、自動検出されたものがデフォルトになります）、`.eic/` を作成してインデックスを構築します。選択内容は `config.json` の `engine` に保存されます |
| `eic update [--full]` | 差分更新を行います（`--full` で完全再構築） |
| `eic status` | インデックスの鮮度、ノード数・エッジ数、`unresolved` / `unindexed` の件数を表示します |
| `eic scene-map [scene] [--depth N]` | 階層の骨組みを表示します。Transform やデフォルト値のみのコンポーネントは折りたたまれます |
| `eic inspect <target>` | ノード、コンポーネント、オーバーライドされた値、イベント、参照を表示します |
| `eic wiring <target>` | コード ⇔ シーン / UI / イベント間のリンクを双方向に表示します |
| `eic impact <target...> \| --git [--depth N]` | ターゲットに依存するファイル、シーン、プレハブを表示します |
| `eic read <target> [--lines A:B]` | ソースコードの該当行を表示します（プロジェクト外のパスは拒否されます） |
| `eic query <text> [--intent I] [--level L0\|L1\|L2]` | 適応型検索：完全一致、FTS5、任意の埋め込み（embeddings）、グラフ検索を組み合わせて実行します |
| `eic errors [--dedup]` | コンパイルエラーおよびランタイムエラーを表示します。`--dedup` でグループ化します（発生回数、初回、最終、関連ノード） |
| `eic feedback --session ID --useful URI... [--failed]` / `--summary` | セッションにラベルを付与します。`--summary` で L3 昇格率、リトライ率、エラー収束率を表示します |
| `eic bench [--suite FILE] [--config A,B,C]` | A（grep+read ベースライン）vs B（構造インデックス）vs C（埋め込み＋学習済み重み）を比較します |
| `eic tune [--suite FILE] [--method grid\|logreg\|gbdt] [--apply]` | インテントごとの重みを最適化します。スイートのどのタスクもリグレッションしない場合のみ書き込まれます |
| `eic inbox-serve [--port 7781]` | Roblox Studio プラグイン向けの localhost HTTP エンドポイント（`POST /delta`、`POST /errors`）を起動します |
| `eic patch <file\|json> [--dry-run\|--apply]` | ノード URI 指定の構造化パッチ：差分・影響範囲・ロックハッシュの確認（デフォルトはドライラン）、またはバックアップ・検証・ロールバック付きでの適用を行います |
| `eic agents-md [path] [--remove]` | フォルダの AGENTS.md に EIC の1行（目印 `<!-- eic -->`）を足します（`--remove` で外す。無ければ作成） |
| `eic remap [--yes]` | 索引・ログ・キャッシュ・`inbox/done/`・`backups/`・学習した重みを表示し、`--yes` で消して保存済みのエンジンで再構築します（エンジン・`exclude`・埋め込み設定・`bench.jsonl`・未適用の inbox は残す） |
| `eic reset [--yes]` | `.eic/` と AGENTS.md の EIC 行を表示し、`--yes` で消します |
| `eic model pull [--variant all\|vulkan\|cpu]` | llama-server と埋め込みモデルを取得して SHA256 を検証します（2 回目以降は検証のみ） |
| `eic embed status` / `eic embed stop` | 導入済みのビルド・モデル・起動中のサーバー（URL、アイドル時間）を表示 / すぐに停止します |
| `eic self-update [--check]` | この git clone の `pyproject.toml` の版を上流と比べ、新しければ `git pull --ff-only` と `pip install -e` を行います（未コミットの変更があれば拒否） |

`<target>` には、URI、プロジェクト相対パス、修飾名（`PlayerController.ApplyDamage`）、階層パス（`Canvas/HUD/HealthBar`）、または単なる名前を指定できます。

共通オプション: `--root`、`--json`、`--limit N`（デフォルト 20）、`--no-update`、`--no-embed`、`--session ID`、`-v`。

終了コード: 0 正常終了、1 内部エラー、2 引数不正、3 インデックス未作成、4 ターゲット未検出、5 未実装、6 却下（チューニングされた重みセットがリグレッションゲートを通過できなかった場合、または P6 パッチの拒否）、7 `E-EMBED`（埋め込みが有効なのにモデルの取得・起動・応答に失敗。メッセージに `eic model pull`・`eic embed status`・`--no-embed` を示します）。

## 出力形式

```text
TASK: wiring GameOverUI.ShowGameOver
ROUTE: exact+graph

FINDINGS:
- BINDS_EVENT <-: unity://scene/Assets/Scenes/Main.unity::Canvas/RetryButton#Button
  source: Assets/Scenes/Main.unity:98-121
  confidence: confirmed
  evidence: BINDS_EVENT from unity://scene/Assets/Scenes/Main.unity::Canvas/RetryButton#Button (m_OnClick -> GameOverUI.ShowGameOver)

NEXT:
- 1 calls into engine/runtime APIs hidden (external)

INDEX:
- status: fresh
- unresolved_refs: 1
- unindexed_files: 0
```

`--json` を指定すると、同じ内容が JSON 形式で出力されます。

URI は `{engine}://{domain}/{path}::{qualname}` の形式に従います：`unity://script/...::Class.Method`、`unity://scene/...::Canvas/HUD#Component`、`unity://prefab/...`、`unity://asset/<path>`。

## 仕組み

```mermaid
flowchart LR
    CLI["eic CLI<br/>cli.py"] --> IDX["indexer.py<br/>スキャン、抽出、適用、解決"]
    CLI --> Q["graph/query.py<br/>scene-map, inspect, wiring, impact"]
    IDX --> AD["EngineAdapter<br/>adapters/base.py"]
    AD --> U["Unity アダプタ<br/>.meta GUID、Unity YAML、tree-sitter C#"]
    AD --> D["ダミーアダプタ（テスト用）"]
    IDX --> ST[("SQLite<br/>.eic/index.db")]
    IDX --> RS["graph/resolve.py<br/>確信度判定"]
    RS --> ST
    Q --> ST
    Q --> OUT["output.py<br/>テキスト / JSON"]
```

- **差分更新（Incremental update）**: 各アセットとその `.meta` ファイルが 1 つのユニットを構成します。変更されたユニットのみが再抽出されます。URI が変わらない限りノードの ID は維持され、`content_hash` が変更されたノードのみが書き込まれます。
- **参照解決（Resolution）**: 名前による参照（C# の呼び出し、基底型）および GUID による参照は、更新のたびにグラフ全体で再解決されるため、ファイル間のリンクが古いままになることはありません。
- **確信度（Confidence）**: GUID、シリアライズされた参照、イベントリンクは `confirmed`、一意な名前一致は `likely`、候補が複数ある場合は `guess`、`SendMessage("X")`・`Invoke`・`GetComponent("X")`・`Find("X")` は `dynamic_suspect`、存在しない GUID は `unresolved` となります。Unity や .NET の API は `external` としてマークされ、`unresolved` にはカウントされません。

## 検索（`eic query`）

- **ルーティング**: `--intent locate|inspect|debug|impact|search|prepare` で明示指定するか、クエリ文から自動推定します（URI → `inspect`、単一の識別子 → `locate`、例外名やスタックトレース → `debug`、"impact / 影響" → `impact`、"追加したい" → `prepare`、その他 → `search`）。
- **シグナル**: E 完全一致（URI、パス、修飾名、名前）、L ノードごとのユニットテキストに対する FTS5 トライグラム検索（シグネチャ、リレーション、変更されたプロパティ、上限付きの本体抜粋。1〜2 文字の語には LIKE を使用）、D 埋め込み、G 上位シードのグラフ近傍、H git の変更 / 記録されたエラー / 過去の useful ラベル。インテントごとの重みは `config.json`（`weights.<intent>`）に保存されます。
- **埋め込み（Embeddings）**: 既定で有効、かつ必須です。EIC が llama.cpp の `llama-server`（まず Vulkan 版、失敗したら CPU 版）と Qwen3-Embedding-0.6B を localhost の空きポートで自前に起動します。`init`・`update`・`query` が必要とした時点で起動し、コマンドをまたいで再利用し（`runtime/server.json`）、30 分使われなければ止めます（`idle_minutes`）。取得・起動・応答に失敗すると `init`・`update`・`query`・`remap` は `E-EMBED`（終了コード 7）で止まります。`--no-embed` でそのコマンドだけ埋め込みなしで動き、`.eic/config.json` の `"embedding": {"enabled": false}` でプロジェクトごとに無効にできます（`eic status` が警告します）。Ollama も選べます：`"embedding": {"backend": "ollama", "model": "qwen3-embedding:0.6b"}`。ベクトルは `update` 時にテキストが変わったユニットだけ作り、クエリベクトルは `.eic/cache/qvec.sqlite` にキャッシュします。識別子の完全一致で解決できるクエリではモデルを呼びません。`ROUTE` の末尾は `semantic:on`、`off`（`--no-embed` または無効）、`skipped` のいずれかです。
- **レベル**: L0 は概要（エンジン、サブシステム、シーン、鮮度）、L1 は確信度と根拠付きのノード一覧（デフォルト）、L2 はさらにシグネチャ、オーバーライドされたプロパティ、結線、関連エラーを追加します。いずれのレベルでもソースコードの行自体は出力されません。L3 には `eic read` を使用してください。

## フィードバック、ベンチマーク、チューニング

- すべてのコマンド実行時に `query_logs` へ 1 行が書き込まれます（インテント、ルート、返却されたノード ID、レイテンシ。クエリ文字列やソースコード自体は記録されません）。`--session` ごとに自動観測される項目は、L3 昇格（返却されたノードが後から `read` で開かれたか）、リトライ（60 秒以内の再クエリ）、エラー収束（`debug` クエリ後のエラー減少）です。`eic feedback` は明示的な useful / failed ラベルを付与でき、これは履歴シグナルにも反映されます。
- ベンチマークスイートは JSONL 形式です：`{"id", "text", "intent"?, "expected": [uri...], "category"}`（デフォルトは `.eic/bench.jsonl`、`tests/bench/unity_min.jsonl` にサンプルがあります）。`bench` は成功率、概算トークン数（ASCII 4 文字または非 ASCII 1 文字を 1 トークンとして換算）、検索回数、リトライ回数、レイテンシ、インデックス時間を報告します。埋め込みに接続できない場合、構成 C は `skipped` になります。
- `tune` で `logreg` / `gbdt` を使用するには `pip install -e ".[learn]"`（scikit-learn）が必要です（`grid` には追加パッケージは不要です）。`--apply` は、以前成功していたタスクが 1 つも失敗せず、かつ成功率が低下しない場合のみ `config.json` の `weights` を更新します。

## エラー

Unity: `plugins/unity/Editor/EicErrorExporter.cs` をプロジェクト内の任意の `Editor/` フォルダにコピーします。これにより、コンパイルエラーおよびランタイムエラー、例外、アサート、警告が `.eic/errors.jsonl` に追記されます（`.eic/` が存在する場合のみ）。EIC はこれらを種別と正規化されたメッセージ・スタック（数値、アドレス、GUID、行番号をマスク済み）でグループ化し、各グループを該当するメソッドやファイルにリンクして `kind=error` ノードとして保存します。これにより、`query`、L2、履歴シグナルからエラーを参照できるようになります。`errors.jsonl` が変更されると、ソースファイル変更時と同様にインデックスは `stale` 状態になります。

Roblox: `eic inbox-serve` を実行すると、Studio プラグイン `plugins/roblox/EicPlugin.server.luau` が出力エラーを送信します。Unreal: `Saved/Logs/<Project>.log` からエラーを読み取ります（Blueprint コンパイルエラー、`Error:` 行、コールスタック付きの "Accessed None" スクリプト警告、MSVC/clang エラー）。テキスト内に `/Game/...` パスが含まれる場合、そのアセットにエラーがリンクされます。

## 対応エンジン詳細

- **Roblox**（`*.project.json` または `*.rbxlx`）: Rojo ツリーと `$path` マウントからインスタンス階層を構築します（`roblox://place/game::ReplicatedStorage/Remotes/DamageEvent`）。`*.meta.json` のプロパティと属性は対応するスクリプトに属します。Luau の関数、`require`（`IMPORTS`）、RemoteEvent/BindableEvent の `:Connect` / `:Fire*`（`BINDS_EVENT`：静的パスは `likely`、`WaitForChild("…")` 文字列は `dynamic_suspect`）を抽出します。ファイルの追加・削除があるとツリーが再読み込みされます。
- **Unreal**（`*.uproject`）: tree-sitter-cpp による解析前に、UE のリフレクションマクロを行番号を保ったまま空白化します。`UCLASS`/`USTRUCT` 型、`UFUNCTION`、`UPROPERTY` フィールド、デリゲート、メソッド定義と呼び出し、プロジェクト内の `#include`、`TEXT("/Game/…")` アセットパス（`REFS_ASSET`、`dynamic_suspect`）を抽出します。`.uasset`/`.umap` は、エディタプラグイン `plugins/unreal/EicExporter`（`OnPackageSaved` フック、`-run=EicExport` コマンドレット）によって Blueprint グラフ、AssetRegistry 依存関係、CDO オーバーライド、レベルアクタがエクスポートされるまでは `unindexed` 扱いになります。

### Inbox

エディタプラグインは `.eic/inbox/*.jsonl` に GraphDelta の行を書き出します（1 行につき 1 ユニット。詳細は [docs/spec/P2-P6.md](docs/spec/P2-P6.md) を参照）。これらは次回の更新またはクエリ時にプロジェクトファイルの処理後に適用され（ファイル側ですでに定義されているノードはファイル側が維持されます）、その後 `inbox/done/` へ移動され、完全再構築時に再適用されます。`"deleted": true` を含むレコードはそのユニットを削除します。

## パッチ適用（`eic patch`）

```json
{"target_uri": "unity://scene/Assets/Scenes/Main.unity::Canvas/HUD/HealthBar",
 "expected_hash": "sha256:<ドライランの出力から取得>",
 "operations": [{"op": "set_prop", "component": "HealthBar", "key": "maxValue", "value": 150}]}
```

- Unity: `set_prop`（シーン、プレハブ、またはアセット内のコンポーネントにおける 1 行のトップレベルフィールド）および `bind_event`（`{"op": "bind_event", "component": "Button", "source": "m_OnClick", "target_uri": "<メソッド URI>"}` で void 型の永続コールを追加。受け手コンポーネントが複数ある場合は `target_component` で選択）に対応しています。プレハブインスタンスのオーバーライドに対するパッチは非対応です。
- Roblox: インスタンスを定義する JSON に対して `set_prop` / `set_attribute` を適用します。対象はスクリプトの `*.meta.json`（存在しない場合は新規作成）、`*.model.json` ノード、またはプロジェクトツリー（`$properties` / `$attributes`）です。`.rbxlx` および Studio からエクスポートされたインスタンスへのパッチは非対応です。
- Unreal: 未サポート（終了コード 5）。

ドライラン（デフォルト）では、差分、ターゲットの依存元、および `expected_hash`（ターゲットを定義するファイルの SHA-256。ノードの `content_hash` も受理されます）を表示します。`--apply` にはこのハッシュが必要であり、その間にファイルが変更されていた場合は終了コード 6 で拒否されます。適用時には新しいテキストの構文を検証し、元のファイルを `.eic/backups/<time>/` に保存した上で書き込みとインデックス更新を行い、ターゲットが消失したり未解決参照が増加したりした場合はロールバックします（終了コード 6）。

## プロジェクト内に作成されるファイル

`<project>/.eic/`: `index.db`、`config.json`（除外パターン、埋め込みおよび重みの設定）、`inbox/`、`logs/eic.log`、`cache/`（クエリベクトル）、`backups/`（パッチのスナップショット）、および `.gitignore`。EIC がプロジェクトファイル自体を変更するのは `eic patch --apply` を実行した場合のみです。AGENTS.md の EIC 行を変えるのは `eic agents-md` と `eic reset` だけです。

## 開発

```powershell
pip install -e ".[dev,learn]"
ruff check src tests
mypy
pytest -q
```

テストデータは `tests/fixtures/unity_min/`（小規模な Unity 風プロジェクト）にあります。テストは fake の埋め込みバックエンドを使います。`tests/test_llama.py` は、`eic model pull` 済みなら実際の llama-server も動かします（無ければ skip）。

## ライセンス

MIT