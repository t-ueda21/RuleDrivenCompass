# 工程 Skill と成果物テンプレート

[作業前 Skill](../preflight/SKILL.md) で提示した開発区分と作業範囲に従い、表から該当する工程の Skill とテンプレートを選ぶ。各 Skill に実施手順、必須項目、完了条件を記載している。各工程の確認基準とテンプレートは、各 Skill の `references/` にある。

表の順序は本番の９工程。試作では要件定義、実装、総合試験の Skill とテンプレートを共用する。連続する作業範囲は、作業前 Skill が示す開発区分ごとの工程順に沿って選ぶ。

各工程で確定する項目は、依頼・上流仕様・当該成果物を照合する。工程期限の記載例、課題の決定値と正式な成果物の確認方法は[工程の決定事項と反映確認](../../documents/phase-decisions.md)を参照する。

公開済みの版を改訂する場合は[変更管理 Skill](../change-control/SKILL.md)を併用する。影響する工程は既存の設計書・図・試験書・利用資料を改訂し、対象外の工程はその理由を変更影響記録に残す。

要件定義で画面を新設・変更する場合は、[画面試作 Skill](requirements-definition/screen-prototype/SKILL.md) を併用する。

| 工程 | Skill | 成果物テンプレート |
| --- | --- | --- |
| 調査 | [調査 Skill](investigation/SKILL.md) | [調査報告書](investigation/references/template.md) |
| 要件定義 | [要件定義 Skill](requirements-definition/SKILL.md) | [要件定義書](requirements-definition/references/template.md) |
| 基本設計 | [基本設計 Skill](basic-design/SKILL.md) | [基本設計書](basic-design/references/template.md) |
| 詳細設計 | [詳細設計 Skill](detailed-design/SKILL.md) | [詳細設計書](detailed-design/references/template.md) |
| 実装 | [実装 Skill](implementation/SKILL.md) | [実装記録](implementation/references/template.md) |
| 単体試験 | [単体試験 Skill](unit-testing/SKILL.md) | [単体試験書](unit-testing/references/template.md) |
| 結合試験 | [結合試験 Skill](integration-testing/SKILL.md) | [結合試験書](integration-testing/references/template.md) |
| 総合試験 | [総合試験 Skill](system-testing/SKILL.md) | [総合試験書](system-testing/references/template.md) |
| リリース | [リリース Skill](release/SKILL.md) | [リリース書](release/references/template.md) |

## テンプレートの利用

図を使うときは[工程と読者に合わせた図の作成基準](../../documents/design-diagrams.md)を適用する。要件定義では利用者の操作と結果、基本設計では対象範囲と連携、詳細設計では実装と試験に必要な内部処理を示す。詳細設計のDB変更には[DB設計付表](detailed-design/references/database-design-template.md)を使用する。

試験で予期しない結果が出たら、[単体の不具合分析](unit-testing/unit-defects/SKILL.md)、[結合の不具合分析](integration-testing/integration-defects/SKILL.md)、[総合の不具合分析](system-testing/system-defects/SKILL.md)から該当するSkillを選ぶ。各工程で専用の不具合管理表を使用する。同一原因による工程間の関連は代表 D-ID を参照する。

- 成果物を新規作成するときはテンプレートの見出しと欄を使う。既存の成果物があるときは該当箇所を更新する。導入先の指定書式があるときは、テンプレートの各項目を指定書式の対応箇所で記録・確認する。
- [工程文書の書き方と確認](../../documents/document-records.md)に沿って、読者に必要な結論を先に書く。必須・補足欄には結果か根拠を記録し、該当しない補足や開発区分には理由を添える。既存の成果物・試験コード・ログも根拠に使える。
- レビューでは全項目の記入状況、必須項目の根拠、対象 ID を照合する。工程をまたぐ未決事項は[課題管理 Skill](../issue-tracking/SKILL.md)で発見時に登録する。当該作業の着手前・完了前に必要な判断と反映は[工程ゲート](../../documents/phase-gates.md)で確認する。

Excelでは１フェーズにつき１ブックをプロジェクト直下の `books/` に出力する。「タイトル」「変更履歴」に続けて、関連する章をまとめたシートを配置する。[シート構成](../../documents/excel-sheets.md)と[出力手順](../../documents/excel-export.md)を参照する。
