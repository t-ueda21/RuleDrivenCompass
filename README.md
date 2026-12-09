# Rule Driven Compass

Rule Driven Compass（RDC）は、CodexとClaude Codeで開発工程・検証・報告の手順を共用するプラグイン。対象プロジェクトの `.compass/` に、9工程とリリース後の変更管理を含むワークフローSkill、技術ガイド、Markdownの設計・試験テンプレート、フェーズゲートを配置する。

`main` の工程判定では、成果物の原本と証跡を確認する。Excel出力を含む従来の構成は [Develop ブランチ](https://github.com/t-ueda21/RuleDrivenCompass/tree/Develop) に保存している。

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
3. 案件の課題は `.compass/records/issue-log.md` の13列で確認する。顧客の回答と開発側の反映は同じ課題 ID で追跡し、操作履歴と工程判定は同フォルダのSQLiteに記録する。[課題管理の手順](plugins/compass/skills/compass-setup/assets/compass/workflow/issue-tracking/SKILL.md)
4. Codexの通常チャットは、信頼済みの終了時フックで推奨の欠落を検出する。最終回答を表示前に検査する場合は、導入先の `.compass/workflow/scripts/run_codex.py` を使う。[報告・検査の利用方法](plugins/compass/skills/compass-setup/assets/compass/workflow/postflight/references/reporting.md)

再セットアップは既存の案件記録とプロジェクト指示を保持する。共通ファイルの同じパスに異なる内容がある場合は差分を確認し、配布版へ更新するときにセットアップスクリプトへ `--update` を指定する。`main` への更新時は、旧配布版と一致するExcel出力用の共通ファイルを導入コピーから除外する。

単体・結合・総合試験では、試験計画を固定して初回の操作から記録し、全ケースを一巡した後に修正・再試験する。試験書と完了報告には、初回と最終の件数、手順エラー・実施不能・再判定の根拠も表示する。[試験記録の手順](plugins/compass/skills/compass-setup/assets/compass/documents/test-history.md)

独自書式の試験対象IDは、原資料の宣言または確認者が記録した対応表で照合する。リリース時は工程レビューと公開可否を表示し、公開不可・保留の場合は配布への引き渡しを止める。[工程ゲートの使い方](plugins/compass/skills/compass-setup/assets/compass/documents/phase-gates.md)

設計図・DB付表、外部サービスと実機の準備判定、試験の3列書式・工程別不具合管理表・日本時間による帳票の日時表記は、導入先と同じ[文書手順の目次](plugins/compass/skills/compass-setup/assets/compass/documents/README.md)から確認できる。

## RDC本体の開発

共通ファイルの編集元は [`plugins/compass/skills/compass-setup/assets/compass/`](plugins/compass/skills/compass-setup/assets/compass/README.md)。Skillの変更やガイドの追加はここで行う。配布と自動テストは、この原本を使う。

RDC自身の開発にRDCを使うときは、クローン後にリポジトリのルートで実行する。

```sh
uv run plugins/compass/skills/compass-setup/scripts/setup.py --project .
```

ルートの `.compass/` はローカルで使う導入コピーで、Git管理外。原本を編集した後や `git pull` で更新した後は、上のコマンドに `--update` を付けて手元に反映する。案件ごとの課題・試験記録は導入先の `.compass/records/` に保存する。

配布内容の確認には `uv run scripts/package_compass.py --check` を使う。ZIPが必要な場合は `--dist` で作成し、`--dist --check` で照合できる。どちらもルートの `.compass/` は不要。
