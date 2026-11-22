# Compass の参照先

依頼ごとに、最初に [Compass の対話と判断](principles/README.md) を読み、そこに示す原則を各回答と成果物に適用する。着手から完了報告までは [ワークフロー](workflow/README.md) に従う。参照パスは `.compass/` が基準。

| タイミング | 参照先 |
| --- | --- |
| 着手前 | [作業前 Skill](workflow/preflight/SKILL.md) |
| 分類・判定基準の設計、既存案の要否の相談、目的の解釈で結論が変わる判断 | [目的確認 Skill](workflow/clarify-purpose/SKILL.md) |
| 作業・検証 | [ワークフロー](workflow/README.md)、[工程 Skill と成果物テンプレート](workflow/phase/README.md)、[技術ガイド](guide/README.md) |
| 試験前の計画・各回の実行・初回と最終の報告 | [試験の初回記録](documents/test-history.md) |
| 記事の構成設計・執筆・レビュー | [記事作成・レビューの基準](documents/article-standards.md) |
| 基本・詳細設計で図を作成する、DBを設計する | [設計図](documents/design-diagrams.md)、[DB設計付表](workflow/phase/detailed-design/references/database-design-template.md) |
| 実装・試験に必要な契約、権限、外部サービス、実機を確認する | [外部資源の準備判定](documents/readiness.md) |
| 試験時の不合格・判定不能・実施不能から原因と再試験をたどる | [不具合管理の手順](documents/defect-tracking.md) |
| 全工程で後の作業に影響する未決事項を発見したとき、判断・反映を記録するとき | [課題管理 Skill](workflow/issue-tracking/SKILL.md) |
| 結果報告 | [作業後 Skill](workflow/postflight/SKILL.md) |
| 工程判定・文書の記録・確認・Excel出力 | [共通の文書手順](documents/README.md) |
| 案件ごとの課題台帳・工程判定 | [記録の作成方法と保存先](records/README.md) |

## 適用条件

作業前の４項目、依頼・既存仕様、変更の影響を以下の条件と照合し、該当する参照先をすべて選ぶ。

| 種別 | 適用条件 | 参照先 |
| --- | --- | --- |
| 工程 Skill | 開発区分と作業範囲を照合し、今回含まれる工程の Skill を選ぶ。 | [工程別の参照先](workflow/phase/README.md) |
| 技術ガイド | 今回の作業に Python が関係する。 | [Python ガイド](guide/python/README.md)（本文作成予定） |
| 確認ルール | 既存データの構造、制約または移行に影響する。 | データ移行（作成予定） |
| 確認ルール | 公開 API の応答、入力、その他の契約に影響する。 | API 互換性（作成予定） |

参照先の本文が未整備の場合は、導入先の既存指示・仕様・検証手順を参照する。空ファイルや案内のみの README は本文未整備として扱う。

工程 Skill には適用条件、実施手順、必須項目、完了条件を記載する。必須欄と補足欄の記録方法は [共通の記録・確認ルール](documents/document-records.md) を参照する。工程ごとの確認基準と記入用テンプレートは、各 Skill の `references/` を参照する。確認ルールには適用条件、成果物または確認項目、完了条件を記載する。参照先の変更はこの README に、工程と Skill の対応は [工程の README](workflow/phase/README.md) に反映する。
