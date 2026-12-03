---
name: preflight
description: Use before starting Rule Driven Compass work (作業前). Classifies the target, development mode, phase range, and relevant technologies and displays the four-line preflight.
---

# Compass の着手前ルール

着手前に、今回の判断を左右する条件について依頼原文・既存仕様・[課題管理表](../issue-tracking/SKILL.md)の最新決定を照合する。顧客判断の根拠が未確定なら、[目的確認 Skill](../clarify-purpose/SKILL.md) に従い、今回の対話で本人に質問する。既回答の事項は根拠を再利用する。

回答によって４項目が変化する場合は、該当項目を「未確認」と表示する。回答に依存する設計・実装・工程判定は保留。独立した作業は確定済みの範囲で継続する。

依頼や上流仕様に工程の決定期限がある場合は、実際の入力資料と確定対象を着手前に特定する。単独工程では `--input-evidence` で該当資料を登録する。会話で受領した条件も原文と出所を工程文書に記録する。[工程の決定事項と反映確認](../../documents/phase-decisions.md)

既存製品への追加・変更では、配布記録・タグ・既存資料から対象の公開版を確認する。公開後の変更には、4項目の「作業範囲」に影響する工程を記載し、[変更管理 Skill](../change-control/SKILL.md)で編集前の版を登録する。同名製品の複数版など、対象を特定できず仕様が変わる場合は依頼者に確認する。

依頼、既存のプロジェクト指示、技術を示す設定ファイルを必要な範囲で読み取り、着手に必要な事実を確認する。依頼された作業を始める前に、次の４項目をこの順序で１行ずつ、１つの `text` コードブロックで提示する。値は今回の依頼に合わせる。

```text
作業対象　導入先プロジェクトの作業
開発区分　本番
作業範囲　実装〜単体試験
作業内容　GitHub、Python、SQLite、pytest
```

[４項目の判定基準](references/classification.md) で、開発区分、担当する工程、関連する技術・確認ルールを照合する。
