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
- 実装は未コミット（SPEC は最初のコミットのみ規定）。コミットするかは利用者の判断
- CI は push 後に未実行（YAML 構文のみ確認）
- checker の低指摘で未対応：read がルート内のバイナリ（.eic/index.db 等）も読める、JSON の candidates が文字列
- 実 Unity プロジェクトでの性能測定（SPEC 未決事項）
### 次の最初のアクション
- 実装をコミットするか利用者に確認 → 実プロジェクトで `eic init` を試し、速度と取りこぼしを見る。その後 `/code` で P2（FTS5・Embedding・query）の聞き取り

## 作業記録
- 2026-12-15 P0+P1 実装。pytest 41 件・ruff・mypy・制御文字すべて合格。checker 指摘（中1・低4）を修正
