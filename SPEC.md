# Engine Intelligence Core（EIC）P0+P1 仕様書
作成：2026-12-15（/code）　状態：実装済み（P0+P1）

要件定義：[engine_intelligence_core.md](engine_intelligence_core.md)（全体 P0〜P6）。本書はそのうち今回作る **P0＋P1（Unity 縦串）** の範囲と決定事項を定める。要件定義に書いてあることは本書でも有効で、本書は範囲と実装上の決定を足す。

## 目的と完成の基準
- 目的：Unity プロジェクトの C#・シーン・Prefab・GUID を1つの SQLite グラフに索引し、AI エージェントが原文を丸読みせずに構造・結線・影響範囲を根拠と確実度つきで引けるようにする。
- 完成の基準：
  1. P0：`eic init`／`eic status`／`eic update [--full]` が動き、ダミーアダプタで `nodes`/`edges`/`props` の追加・更新・削除と差分更新がテストで通る。
  2. P1：`tests/fixtures/unity_min/` に対し `eic init` → `scene-map`／`inspect`／`wiring`／`impact`／`read` が、要件定義 §6.2 の標準形式（`--json` でも）で `confirmed`／`likely`／`guess`／`dynamic_suspect`／`unresolved` を区別して返す。
  3. fixture のファイルを1つ書き換えて `eic update` すると、変更分だけが再抽出され、結果に反映される（テストで確認）。
  4. `ruff`・`mypy`・`pytest` がすべて通り、GitHub Actions（windows-latest）でも同じものが動く。

## 環境
- 言語・バージョン：Python 3.12（`requires-python >=3.12`）
- 依存：`tree-sitter>=0.27`、`tree-sitter-c-sharp>=0.24`。ほかは標準ライブラリ（`argparse`・`sqlite3`・`hashlib`・`json`・`logging`・`pathlib`）。開発用：`pytest`・`ruff`・`mypy`
- 実行環境：Windows PowerShell（パスは `pathlib` で扱い、URI 内は常に `/` 区切り）
- 配布の形：ソース公開（MIT）。`pip install -e .` で `eic` コマンド（`[project.scripts]`）。`python -m eic` でも動く

## フォルダ構成
```text
engine_intelligence_core/
├─ pyproject.toml          # 依存・eic エントリポイント・ruff・mypy・pytest 設定
├─ README.md / CHANGELOG.md / LICENSE / SPEC.md / engine_intelligence_core.md
├─ .gitignore
├─ .github/workflows/ci.yml
├─ src/eic/
│  ├─ __init__.py / __main__.py
│  ├─ cli.py               # argparse、共通オプション、終了コード
│  ├─ config.py            # .eic/config.json の読み書きと既定値
│  ├─ logs.py              # ログ基盤（.eic/logs/eic.log、query_logs への記録）
│  ├─ uri.py               # 統一 URI の組み立て・分解
│  ├─ output.py            # 標準テキスト形式と --json
│  ├─ store/
│  │  ├─ schema.py         # 全6テーブル＋FTS 用は作らない（P2）
│  │  └─ db.py             # CRUD、GraphDelta の原子的適用、meta
│  ├─ adapters/
│  │  ├─ base.py           # EngineAdapter 契約、EngineInfo/ChangeSet/GraphDelta/SourceExcerpt/NormalizedError
│  │  ├─ registry.py       # detect の順番づけ
│  │  ├─ dummy.py          # P0 テスト用
│  │  └─ unity/
│  │     ├─ adapter.py     # detect/scan_changes/extract/read_l3/collect_errors
│  │     ├─ guid.py        # .meta → GUID 表
│  │     ├─ yaml_doc.py    # Unity YAML（--- !u!<classID> &<fileID>）の軽量パーサー
│  │     ├─ scene.py       # .unity/.prefab → 階層・コンポーネント・props・イベント配線
│  │     └─ csharp.py      # tree-sitter C# → クラス・メソッド・継承・呼び出し・動的参照
│  └─ graph/
│     ├─ resolve.py        # 名前・GUID 参照の解決と確実度の付与（更新のたびに全体で再実行）
│     └─ query.py          # scene-map / inspect / wiring / impact の探索
└─ tests/
   ├─ fixtures/unity_min/  # 小さな Unity 風プロジェクト（下記）
   ├─ test_store.py / test_dummy_adapter.py / test_yaml_doc.py / test_csharp.py
   ├─ test_unity_extract.py / test_resolve.py / test_update_diff.py
   └─ test_cli_e2e.py      # subprocess で eic を通しで動かす
```

## 機能
| # | 機能 | 最初に作る範囲 | 備考 |
|---|---|---|---|
| 1 | SQLite 共通データモデル（要件 §3） | ○ 全6テーブル | `chunks_vec`・`query_logs` は表だけ作る（P2・P4 で使う） |
| 2 | `EngineAdapter` 契約（要件 §4.1） | ○ 読み取り契約 | 書き込み契約は型だけ置き、呼ぶと未実装エラー（P6） |
| 3 | ダミーアダプタ | ○ | P0 の CRUD・差分テスト用。`detect` は `.eic_dummy` ファイルで反応 |
| 4 | `init`／`update [--full]`／`status` | ○ | 問い合わせ前の軽量更新チェック（`stat`）と `--no-update` |
| 5 | Unity：GUID（`.meta`） | ○ | `asset` ノード、GUID→パス表 |
| 6 | Unity：シーン・Prefab の階層 | ○ | GameObject=`scene_node`、Transform の親子＝`CONTAINS`、コンポーネント＝`component`＋`ATTACHES` |
| 7 | Unity：MonoBehaviour ↔ C# の結線 | ○ | `m_Script` の GUID→スクリプト→クラス（`confirmed`） |
| 8 | Unity：プロパティ差分 | ○ | Prefab の `m_Modifications` は `is_override=1`。MonoBehaviour のシリアライズ値は既定値を間引けないため、Unity 組み込みの既定値と同じ値・空参照を除いたものだけを保持 |
| 9 | Unity：UnityEvent 配線 | ○ | `m_PersistentCalls.m_Calls` の `m_Target`＋`m_MethodName` → `BINDS_EVENT`（`confirmed`） |
| 10 | Unity：アセット参照 | ○ | `{fileID, guid}` 参照 → `REFS_ASSET`（`confirmed`）。GUID が見つからなければ `unresolved` |
| 11 | C# 解析（tree-sitter） | ○ | クラス・構造体・インターフェース・メソッド＝`symbol`、`INHERITS`・`CALLS`（名前一致：一意＝`likely`、複数＝`guess`）、`SendMessage`・`Invoke`・`GetComponent("…")`・`Find("…")` 等の文字列参照＝`dynamic_suspect` |
| 12 | `scene-map [scene] [--depth N]` | ○ | 骨格表示。Transform・既定値のみのコンポーネントは折りたたむ |
| 13 | `inspect <uri>` | ○ | 構成・オーバーライド値・アタッチ済みコンポーネント（L2） |
| 14 | `wiring <target>` | ○ | コード ↔ シーン・UI・イベントを双方向に追跡 |
| 15 | `impact <target...\|--git> [--depth N]` | ○ | 逆依存で影響ファイル・シーン・Prefab を特定。`--git` は `git diff --name-only HEAD` の変更ファイルを起点にする |
| 16 | `read <uri> [--lines A:B]` | ○ | L3 原文範囲。ルート外のパスは拒否 |
| 17 | `query`・`errors`・`feedback`・`bench`・`patch` | × | コマンド名だけ登録し、実行すると「未実装（P2〜P6）」と終了コード 5 を返す |
| 18 | Unity エラー取得（Editor スクリプト）・Roblox／Unreal | × | P3・P5 |

## 入力・出力
- 入力：対象 Unity プロジェクトのルート（`Assets/` と `ProjectSettings/ProjectVersion.txt` で検出）。読むのは `.cs`・`.unity`・`.prefab`・`.asset`・`.meta`。
- 出力：要件 §6.2 の標準テキスト形式（既定）、`--json` で同じ内容の JSON。`--limit`（既定 20）で件数を絞り、切った件数を `NEXT` に出す。
- 生成物：`<root>/.eic/`（`index.db`・`config.json`・`inbox/`・`logs/`・`.gitignore`）。対象プロジェクトのほかのファイルは変更しない。
- 終了コード：0 成功／1 内部エラー／2 引数エラー／3 索引がない（`init` 前）／4 対象が見つからない／5 未実装のコマンド。

## 検証の方針
- 方法：実行とテスト（pytest）　時期：モジュールを作るたび　使うツール：quiet_run.py（pytest）／lint_check.py（ruff・mypy・制御文字）
- fixture `tests/fixtures/unity_min/` の中身：
  - `Assets/Scripts/`：`PlayerController.cs`（`MonoBehaviour` 継承、`ApplyDamage` が `HealthBar.SetValue` を呼ぶ、`SendMessage("OnDeath")` を含む）、`HealthBar.cs`、`GameOverUI.cs`（`ShowGameOver`）、同名メソッドを2クラスに置いて `guess` を作る、それぞれ `.meta`
  - `Assets/Scenes/Main.unity`：Canvas/HUD/HealthBar の階層、Button の `OnClick` → `GameOverUI.ShowGameOver`、Player の Prefab インスタンス（`MoveSpeed` をオーバーライド）、存在しない GUID への参照1件（`unresolved`）
  - `Assets/Prefabs/Player.prefab`、`ProjectSettings/ProjectVersion.txt`
- 差分テスト：fixture を一時フォルダにコピーし、`.cs` を1つ書き換えて `update`。再抽出されたファイル数と結果の変化を確かめる。

## 成果物チェックリスト
| 成果物 | 担当（main/fixer） | 確かめ方（Grep・lint・ビルド・目視） | 済 |
|---|---|---|---|
| pyproject.toml（依存・エントリポイント・ruff・mypy・pytest） | main | `pip install -e .` → `eic --help` | ✓ |
| store（スキーマ・CRUD・差分適用） | main | test_store.py | ✓ |
| EngineAdapter 契約・ダミーアダプタ | main | test_dummy_adapter.py | ✓ |
| init／update／status | main | test_cli_e2e.py | ✓ |
| Unity：GUID・YAML・シーン・Prefab・イベント・props | main | test_yaml_doc.py／test_unity_extract.py | ✓ |
| C# 解析 | main | test_csharp.py | ✓ |
| 参照解決と確実度 | main | test_resolve.py | ✓ |
| scene-map／inspect／wiring／impact／read（テキスト・JSON） | main | test_cli_e2e.py | ✓ |
| 差分更新 | main | test_update_diff.py | ✓ |
| 未実装コマンドの終了コード 5 | main | test_cli_e2e.py | ✓ |
| ログ基盤（`.eic/logs/`、query_logs 記録） | main | test_cli_e2e.py | ✓ |
| README（使い方・コマンド例・構成図 Mermaid） | main | 目視 | ✓ |
| CHANGELOG.md・LICENSE（MIT） | main | 目視 | ✓ |
| docstring 方針（公開関数・クラスに1〜3行の docstring） | main | ruff の D 系は使わず checker の目視 | ✓ |
| .gitignore・最初のコミット | main | `git status` | ✓ 最初のコミットのみ（実装は未コミット） |
| CI（.github/workflows/ci.yml：windows-latest で ruff・mypy・pytest） | main | YAML 構文（lint_check config）。実行は push 後 | △ 構文のみ（実行は push 後） |
| lint・型 | main | lint_check.py | ✓ |
| checker によるリグレッション確認 | checker | `git diff` | ✓ |


## 独自の仮定
- 差分更新は「変更ファイルを再抽出 → ノードを URI で突き合わせ、`content_hash` が変わったノード・エッジだけを DB に反映」とする。ノード ID は URI が同じなら保つ。要件 §4.3 の tree-sitter の構文木の差分（`edit`）を使う増分解析は、関数単位のハッシュ比較で代える（効果は同じで実装が単純なため）。
- 名前で結ぶ参照（C# の呼び出しなど）は、更新のたびに全体で解決し直す（ファイルをまたぐ参照の取り残しを防ぐため）。
- Unity YAML は PyYAML を使わず、`--- !u!<classID> &<fileID>` 区切りの文書ごとに必要なキーだけを読む自前パーサーにする（大きなシーンの速度のため）。
- 文字コードは UTF-8 で読み、BOM があれば読み飛ばす。読めないバイトは置換して `unindexed` を付ける。
- 入力の検証は、`read`・`inspect` のパスがプロジェクトルートの外を指さないことの確認だけ（入力は利用者自身のプロジェクトのため）。
- Unity の C# 標準クラス（`MonoBehaviour`・`UnityEngine.*`）への参照は外部定義として `unresolved` ではなく別扱い（エッジの `attrs_json` に `external: true`）にする。
- 出力は色なしの素のテキスト（トークン効率のため）。
- 命名・内部の関数の分け方・エラー文言は慣例で決める。

## 未決事項
- なし（Unity 実プロジェクトでの性能は P1 完了後に実データで測る）

## 変更履歴
- 2026-12-15 作成
- 2026-12-15 checker 指摘で修正：`impact --git` の非 ASCII パス（quotepath・-z・UTF-8）、壊れた config.json と不正な --limit・--lines A>B を終了コード 2 に
- 2026-12-15 実装：`props` に `origin_uri` 列を追加（オーバーライド元を URI で持ち、解決時に `origin_node_id` を埋める）。`edges.dst_id` は未解決時 NULL、参照先の情報は `attrs_json.target` に持つ。init/update の流れを `src/eic/indexer.py` に置いた。名前一致で候補が複数のときは候補ごとに `derived` 行を足す。C# の呼び出しで呼び先がプロジェクト内に見つからないもの（`Debug.Log` 等）は `external`（未解決件数に数えない）
