---
name: compass-setup
description: Use when the user asks to install, initialize, or update Rule Driven Compass (RDC) in the current project. Deploys its shared workflow, guides, templates, and scripts for Codex and Claude Code.
---

# RDCのセットアップ

最初に、プラグイン同梱の [Compass の対話と判断](assets/compass/principles/README.md) と、そこで指定する13項目を読む。導入先にまだ `.compass/` がない初回も、更新時も、セットアップの判断と報告に適用する。

1. 指定された導入先のプロジェクトルートを確認する。導入先で、このSkillに同梱した [セットアップスクリプト](scripts/setup.py) を実行する。スクリプトのパスは、現在読み込んでいるこの `SKILL.md` のフォルダを基準に解決し、空白を含むパスは引用符で囲む。

   ```text
   uv run "<このSkillのフォルダ>/scripts/setup.py" --project "."
   ```

   Python 3.10以上が利用できる環境では、同じスクリプトをPythonで直接実行できる。既存の共通ファイルに差分がある場合は、表示されたファイルと内容を確認する。RDCの配布版への更新を依頼された場合は `--update` を指定する。

2. 導入先の `.compass/README.md` と `AGENTS.md` のRDC参照を確認し、配置先と結果を報告する。通常作業では、導入先の `.compass/README.md` が指定するワークフローに従う。

Codexの終了時検査を使う場合は、プラグインの `Stop` フックをCodexのフック設定で確認し、利用者が信頼した定義を有効にする。更新で定義が変わったときは再確認する。表示前に検査済みの回答を受け取る場合は、導入先の `.compass/workflow/scripts/run_codex.py` を使う。セットアップは案件台帳を作成・置換しない。既存台帳は初回の更新時に引き継ぐ。

既存の24列の課題管理表を13列に変換する場合は、プラグインと導入先の共通ファイルを対応版にそろえ、案件ルートで `uv run .compass/documents/scripts/issue_log.py compact` を実行する。[課題管理表の移行と履歴](assets/compass/workflow/issue-tracking/references/recording.md)
