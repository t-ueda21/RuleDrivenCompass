# Rule Driven Compass

Rule Driven Compass（RDC）は、CodexとClaude Codeで同じ開発工程・検証・報告手順を利用するためのプラグイン。対象プロジェクトに `.compass/` を配置し、共通の対話・判断原則と、作業前・9工程・画面試作・目的確認・課題管理・作業後の14 Skill、技術ガイド、確認基準、テンプレート、コスト試算表、フェーズゲート、Excel出力を提供する。

## インストール

マーケットプレイス名は `rule-driven-compass`、プラグイン名は `compass`。GitHubリポジトリを各クライアントに登録してインストールする。

| 環境 | マーケットプレイスの登録 | プラグインのインストール |
| --- | --- | --- |
| Codex | `codex plugin marketplace add t-ueda21/RuleDrivenCompass --ref main` | `codex plugin add compass@rule-driven-compass` |
| Claude Code | `claude plugin marketplace add t-ueda21/RuleDrivenCompass` | `claude plugin install compass@rule-driven-compass` |

ローカルのチェックアウトを登録する場合は、リポジトリのルートでCodexなら `codex plugin marketplace add .`、Claude Codeなら `claude plugin marketplace add ./` を実行する。

## プロジェクトでの利用

1. 導入先のプロジェクトを開き、Codexでは `$compass:compass-setup`、Claude Codeでは `/compass:compass-setup` を実行する。セットアップにはPython 3.10以上または `uv` を使う。
2. 通常の依頼では `AGENTS.md` から `.compass/README.md` を参照する。Claude Codeでは既存のプロジェクト指示ファイルが優先される場合がある。セットアップは対象プロジェクトの既存の `CLAUDE.md`、`.claude/CLAUDE.md`、`CLAUDE.local.md` の順で最初の1ファイルに、必要に応じて `AGENTS.md` の参照を追記する。上位ディレクトリの指示やクライアント設定を使う場合も、`/compass:compass-workflow` からRDCを直接利用できる。[Claude Codeの指示ファイル仕様](https://code.claude.com/docs/en/memory#when-claude-code-reads-agentsmd)
3. 課題台帳は最初の確認時、工程判定の台帳は最初の工程着手時に、導入先の `.compass/records/` に生成する。設計書・試験書・課題管理表などのExcel成果物は導入先の **`books/`** に保存し、初回出力時にフォルダを作成する。実行例は導入先の `.compass/documents/README.md` から参照する。

再セットアップは既存の案件記録とプロジェクト指示を保持する。共通ファイルの同じパスに異なる内容がある場合は差分を確認し、配布版へ更新するときにセットアップスクリプトへ `--update` を指定する。

単体・結合・総合試験では、試験計画を固定して初回の操作から記録し、全ケースを一巡した後に修正・再試験する。試験書と完了報告には、初回と最終の件数、手順エラー・実施不能・再判定の根拠も表示する。[試験記録の手順](plugins/compass/skills/compass-setup/assets/compass/documents/test-history.md)

独自書式の試験対象IDは、原資料の宣言または確認者が記録した対応表で照合する。リリース時は工程レビューと公開可否を表示し、公開不可・保留の場合は配布への引き渡しを止める。[工程ゲートの使い方](plugins/compass/skills/compass-setup/assets/compass/documents/phase-gates.md)

## RDC本体の開発

共通ファイルの編集元は [`plugins/compass/skills/compass-setup/assets/compass/`](plugins/compass/skills/compass-setup/assets/compass/README.md)。Skillの変更やガイドの追加はここで行う。配布と自動テストは、この原本を使う。

RDC自身の開発にRDCを使うときは、クローン後にリポジトリのルートで実行する。

```sh
uv run plugins/compass/skills/compass-setup/scripts/setup.py --project .
```

ルートの `.compass/` はローカルで使う導入コピーで、Git管理外。原本を編集した後や `git pull` で更新した後は、上のコマンドに `--update` を付けて手元に反映する。案件ごとの課題・試験記録は導入先の `.compass/records/` に保存する。

配布内容の確認には `uv run scripts/package_compass.py --check` を使う。ZIPが必要な場合は `--dist` で作成し、`--dist --check` で照合できる。どちらもルートの `.compass/` は不要。
