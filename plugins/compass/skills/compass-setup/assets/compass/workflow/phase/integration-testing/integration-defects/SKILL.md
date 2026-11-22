---
name: integration-defects
description: Use when an RDC integration test finds a contract mismatch, inconsistent side effect, or blocked dependency between connected components.
---

# 結合試験の不具合管理

結合試験で発見した事象は `.compass/records/integration-testing-defect-log.md` に記録し、`books/結合試験不具合管理表.xlsx` に出力する。ほかの工程と同じ原因を確認した場合は、各表の D-ID を代表 ID で関連付ける。

1. 基本設計の契約 ID と接続の両端を特定する。送信内容、受信側の応答、DBや外部サービスの更新前後、タイムアウト・再送の時系列を、対象のケースと RUN の証跡に残す。接続を開始できない場合は、失敗した前提の確認内容と未観測の境界を記録する。
2. 結果登録時に表示された D-ID を結合試験書の「欠陥・処置」に記入する。例えば API が取消成功を返しても DB に行が残る場合、応答と保存状態の両方を同じ観測に付ける。関連する単体試験に同じ原因の D-ID があれば、共有する契約・ログを根拠に代表 ID を指定する。
3. 計画全体の初回一巡後に変更内容と版を記録する。元の接続条件で契約と副作用を再試験し、重複更新や回復・再送が対象ならそれぞれのケースと新しい RUN を確認する。代替先で試した場合は実際に接続した範囲を記録する。

完了前に、契約に対応する不合格・阻害の RUN と D-ID、影響先の各ケースで得た再試験結果または残存影響を照合する。[共通の不具合管理手順](../../../../documents/defect-tracking.md)
