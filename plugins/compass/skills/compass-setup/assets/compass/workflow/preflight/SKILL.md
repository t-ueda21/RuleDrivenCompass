---
name: preflight
description: Use before starting Rule Driven Compass work (作業前). Classifies the target, development mode, phase range, and relevant technologies and displays the four-line preflight.
---

# Compass の着手前ルール

分類・判定基準の設計、既存案の要否の相談では、４項目の確定前に[目的確認 Skill](../clarify-purpose/SKILL.md) を読む。判断に関係する未決事項は[課題管理 Skill](../issue-tracking/SKILL.md) に従い、同じ作業・課題 ID の最新決定を先に照合する。顧客の回答が必要なら照会を記録し、回答後に４項目を提示する。既に回答があれば反映状況を確認する。

分類名や手段だけが指定された依頼では、その結果で何を判断するかを確認する。目的が明確なら、そのまま４項目を提示する。

依頼、既存のプロジェクト指示、技術を示す設定ファイルを必要な範囲で読み取り、着手に必要な事実を確認する。依頼された作業を始める前に、次の４項目をこの順序で１行ずつ、１つの `text` コードブロックで提示する。値は今回の依頼に合わせる。

```text
作業対象　導入先プロジェクトの作業
開発区分　本番
作業範囲　実装〜単体試験
作業内容　GitHub、Python、SQLite、pytest
```

[４項目の判定基準](references/classification.md) で、開発区分、担当する工程、関連する技術・確認ルールを照合する。
