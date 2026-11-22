---
name: system-defects
description: Use when an end-to-end user scenario fails or cannot run against an RDC acceptance condition or proof-of-concept success criterion.
---

# 総合試験の不具合管理

総合試験で発見した事象は `.compass/records/system-testing-defect-log.md` に記録し、`books/総合試験不具合管理表.xlsx` に出力する。ほかの工程と同じ原因を確認した場合は、各表の D-ID を代表 ID で関連付ける。

1. 本番の受け入れ条件 ID または試作の成功条件、利用者・権限・対象版を確認する。どの操作まで進み、どこで期待した表示・通知・最終状態と差が生じたかをケースと RUN に残す。外部アカウントや端末を利用できなければ、阻害理由と確認できた範囲を記録する。
2. 結果登録時の D-ID を総合試験書の「欠陥・処置」に記入し、利用者への影響を示す。例えば予約取消後も通知が届く場合、操作時刻・予約状態・通知の対応を証跡にする。下位工程の原因と一致する根拠があれば、工程をまたいで代表 ID にまとめる。
3. 初回一巡後、修正版で発見時の利用経路と影響シナリオを操作し、新しい RUN と最終状態を保存する。例外を受容する場合は承認者・理由・適用範囲・残存影響と承認証跡を管理表に記録し、実測した不合格と受容の判断を両方報告する。

完了前にシナリオ・条件・RUN ごとの観測と、代表 D-ID の各確認結果または未解決の影響を照合する。[共通の不具合管理手順](../../../../documents/defect-tracking.md)
