---
name: compass-workflow
description: Apply Rule Driven Compass to a request in a project that has initialized RDC. Use when project instructions refer to RDC or the user asks to work with Compass.
---

# RDCの通常作業

導入先のプロジェクトルートで `AGENTS.md` と `.compass/README.md` を読み、そこから `.compass/workflow/README.md` と今回の依頼に該当するSkill・ガイドを参照する。後工程に影響する未決事項には作業 ID と課題 ID を使う。相談・確認質問・保留を含む回答の末尾に、今回の作業結果と課題の状態から次に推奨する操作を1件示す。報告を表示前に検査するCLIは導入先の `.compass/workflow/postflight/references/reporting.md` を参照する。

`.compass/README.md` が存在しないプロジェクトでRDCの利用を依頼された場合は、[セットアップSkill](../compass-setup/SKILL.md) を実行する。
