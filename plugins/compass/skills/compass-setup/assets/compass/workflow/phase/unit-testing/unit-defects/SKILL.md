---
name: unit-defects
description: Use when a unit test shows an unexpected return value, state change, exception, or a blocked setup during RDC unit testing.
---

# 単体試験の不具合管理

単体試験で発見した事象は `.compass/records/unit-testing-defect-log.md` に記録し、`books/単体試験不具合管理表.xlsx` に出力する。ほかの工程と同じ原因を確認した場合は、各表の D-ID を代表 ID で関連付ける。

1. 失敗した部品の詳細設計の仕様 ID、境界値や例外条件、使った入力・代替先、期待した戻り値と実測・副作用をケースと RUN に残す。セットアップで停止した場合は、どの処理まで到達したかと阻害理由を記録する。
2. 結果登録時に表示された D-ID を、単体試験書の「欠陥・処置」から参照する。例えば上限で例外が出た場合は、呼び出した値と実際の例外を保存し、仕様・部品の条件式・テストの期待値のどこに差異があるかを調べる。分類・原因は根拠が得られた時点で管理表に追加する。
3. 計画した全工程の初回一巡後に対象を修正する。影響する境界の両側、例外と副作用を修正版で確認し、元のケースに新しい RUN と結果を記録する。別のケースや工程に現れた同一原因は代表 D-ID に関連付ける。

完了前に、対象部品の不合格と阻害の各 RUN を管理表で照合し、修正した場合は根拠と確認 RUN、残存する場合は影響を記載する。[共通の不具合管理手順](../../../../documents/defect-tracking.md)
