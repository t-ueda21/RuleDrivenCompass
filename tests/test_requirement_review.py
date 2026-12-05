"""Review original requests and adopted requirements through the installed RDC commands."""

import json
import sqlite3
import subprocess
from contextlib import closing

from test_decision_workflow import InstalledBookingProject


PHASE = "requirements-definition"
SOURCES = "要求の情報源（必須）"
REQUIREMENTS = "要件一覧（必須）"
HANDOFFS = "未確定事項と依存関係（補足）"
SOURCE = ("予約業務責任者", "取消条件の回答 §1 取消期限", "R-12", "Q-021")
REQUIREMENT = ("R-12 予約取消", "機能", "受取開始の24時間前まで取消を受け付ける。",
               "貸出準備時間の確保。Q-021", "AC-12")
PENDING = ("運用担当", "運用要領 §2 通知方式", "保留（運用担当が通知方式を検討中）", "Q-085")
HANDOFF = ("通知方式", "取消通知の対象", "次工程で通知方式を決める。", "Q-085")


class RequirementReviewTests(InstalledBookingProject):
    def document(self, *, sources=(SOURCE,), requirements=(REQUIREMENT,), handoffs=(), mode="production"):
        path = self.root / "requirements-review.md"
        old = (self.root / "docs/requirements.md").read_text(encoding="utf-8")
        originals = dict(block.split("\n", 1) for block in old.split("\n## ")[1:])
        if mode == "production":
            conditions = "受け入れ条件（本番必須）"
            condition_rows = [(row[-1], row[0], "予約を登録済み", "予約を取り消す", row[2]) for row in requirements]
        else:
            conditions = "仮説と成功条件（試作必須）"
            condition_rows = [(row[-1], row[0], "取消条件を再現可能", "予約の試行データ",
                               "取消処理を実行", row[2]) for row in requirements]
        records = {SOURCES: sources, REQUIREMENTS: requirements, conditions: condition_rows}
        if handoffs:
            records[HANDOFFS] = handoffs
        template = self.root / ".compass/workflow/phase/requirements-definition/references/legacy-template.md"
        document = ["# 要件定義書"]
        for block in template.read_text(encoding="utf-8").split("\n## ")[1:]:
            title, body = block.split("\n", 1)
            if title in records:
                lines = [line for line in body.splitlines() if line.startswith("|")][:2]
                lines.extend("| " + " | ".join(row) + " |" for row in records[title])
                content = "\n".join(lines)
            elif title in originals and title.endswith("（必須）"):
                content = originals[title].strip()
                if mode == "poc":
                    content = content.replace("| 開発区分 | 本番 |", "| 開発区分 | 試作 |")
            else:
                content = "対象外（予約の取消条件だけを確認するため）"
            document.extend(["## " + title, content])
        path.write_text("\n\n".join(document) + "\n", encoding="utf-8")
        return path

    def check(self, path, *, mode="production", expected=0):
        result = subprocess.run(["uv", "run", self.scripts / "check_document.py", PHASE, path, "--mode", mode],
                                cwd=self.root, env=self.env, capture_output=True, encoding="utf-8", timeout=60)
        output = result.stdout + result.stderr
        self.assertEqual(result.returncode, expected, output)
        return output

    def finish(self, path, *, mode="production", expected=0):
        work = "booking-" + mode
        self.gate(work, PHASE, "start", "--scope", PHASE, "--mode", mode)
        return self.gate(work, PHASE, "finish", "--document", path, "--evidence", path,
                         "--review", "confirmed", expected=expected)

    def test_user_scenario_accepts_current_and_legacy_labels_without_a_drawing(self):
        path = self.document()
        source = path.read_text(encoding="utf-8")
        title = "## ユースケースと図（補足）"
        section_start = source.index(title)
        section_end = source.index("\n\n## ", section_start)
        current = ("利用場面・要件 ID", "利用者・開始条件", "通常の操作", "条件によって変わる操作・結果", "利用者が確認する結果", "図・参照先")
        legacy = ("ユースケース・要件 ID", "アクター・開始条件", "前提・基本フロー", "代替・例外フロー", "事後条件", "ユースケース図・参照先")
        for headers, expected in ((current, 0), (legacy, 0), (legacy[::-1], 1)):
            with self.subTest(headers=headers):
                row = "| 予約取消 R-12 | 予約者・受取日時が確定 | 予約を取り消す | 期限後は受付終了 | 取消結果が表示される | 文章で確認 |"
                table = "\n".join(("| " + " | ".join(headers) + " |", "| --- | --- | --- | --- | --- | --- |", row))
                path.write_text(source[:section_start] + title + "\n\n" + table + source[section_end:], encoding="utf-8")
                result = self.check(path, expected=expected)
                if expected:
                    self.assertIn("列見出し", result)

    def test_missing_requirement_among_valid_source_targets_holds_review(self):
        source = (SOURCE[0], SOURCE[1], "R-12、[R-999](#R-12)", SOURCE[3])
        path = self.document(sources=(source,))
        self.assertIn("R-999", self.check(path, expected=1))
        self.assertIn("R-999", self.finish(path, expected=1))

    def test_explicit_id_survives_an_older_caption_and_keeps_other_declared_references(self):
        source = (*SOURCE[:2], "R-12 依頼文側の表現", SOURCE[3])
        self.check(self.document(sources=(source,)))
        for target in ("R-12 R-999", "R-12 旧見出し R-999"):
            with self.subTest(target=target):
                path = self.document(sources=((*SOURCE[:2], target, SOURCE[3]),))
                self.assertIn("R-999", self.finish(path, expected=1))

    def test_orphan_requirement_with_an_acceptance_condition_and_generic_reason_holds_review(self):
        extra = ("R-99 自動延長", "機能", "期限を過ぎた予約を自動延長する。", "利便性の向上", "AC-99")
        path = self.document(requirements=(REQUIREMENT, extra))
        self.assertIn("R-99", self.check(path, expected=1))
        self.assertIn("R-99", self.finish(path, expected=1))

    def test_sources_and_derived_requirements_can_share_ids_and_named_items_in_both_modes(self):
        name = "再送時の 残数・履歴"
        derived = (name, "制約", "再送時も在庫と履歴を1回だけ更新する。",
                   "在庫管理規程 §4 の在庫数と履歴を一致させるため。", "AC-13")
        sources = (
            (SOURCE[0], SOURCE[1], "`R-12`、" + name, SOURCE[3]),
            ("在庫管理規程", "v3 §4 取消時の在庫数と履歴", "予約取消<br>" + name, "該当なし（規程で確定）"),
        )
        for mode in ("production", "poc"):
            with self.subTest(mode=mode):
                path = self.document(sources=sources, requirements=(REQUIREMENT, derived), mode=mode)
                self.check(path, mode=mode)
                self.assertIn("通過", self.finish(path, mode=mode))

    def test_two_rows_declaring_the_same_requirement_id_hold_review(self):
        duplicate = ("R-12 自動延長", "機能", "期限を過ぎた予約を自動延長する。", "取消条件の回答", "AC-99")
        path = self.document(requirements=(REQUIREMENT, duplicate))
        self.assertIn("R-12", self.finish(path, expected=1))

    def test_hidden_original_reference_and_hidden_adoption_reason_hold_review(self):
        source = (SOURCE[0], "<!-- 回答の記録 -->", *SOURCE[2:])
        req = (*REQUIREMENT[:3], "<!-- 合意した理由 -->", REQUIREMENT[4])
        path = self.document(sources=(source,), requirements=(req,))
        output = self.finish(path, expected=1)
        self.assertIn("対象の版・参照先", output)
        self.assertIn("採用理由・要求元", output)

    def test_empty_list_of_targets_does_not_cover_an_original_item(self):
        source = ("在庫担当者", "在庫規程 §4 再送時の履歴", "、<br>／", "該当なし（規程で確定）")
        path = self.document(sources=(SOURCE, source))
        self.assertIn("在庫規程", self.finish(path, expected=1))

    def test_item_names_with_a_shared_technology_prefix_stay_independently_addressable(self):
        names = ("API 取消受付", "API 取消通知")
        sources = ((SOURCE[0], SOURCE[1], names[0], SOURCE[3]),
                   ("予約業務責任者", "原依頼 §3 通知", names[1], "該当なし（依頼で確定）"))
        requirements = ((names[0], *REQUIREMENT[1:]),
                        (names[1], "機能", "取消成立時に担当者へ通知する。", "原依頼 §3", "AC-13"))
        self.check(self.document(sources=sources, requirements=requirements))

    def test_agreed_exclusion_accepts_original_decision_without_creating_an_issue(self):
        exclusion = ("予約業務責任者", "原依頼 §3 通知", "対象外（通知は現在の手動運用を継続）",
                     "11月20日の業務責任者レビュー議事録 §2")
        path = self.document(sources=(SOURCE, exclusion))
        self.check(path)
        self.assertIn("通過", self.finish(path))

    def test_exclusion_without_a_decision_reference_holds_review(self):
        for reference in ("該当なし（未合意）", "未承認", "（ ）"):
            with self.subTest(reference=reference):
                exclusion = ("予約業務責任者", "原依頼 §3 通知", "対象外（現在の手動運用を継続）", reference)
                path = self.document(sources=(SOURCE, exclusion))
                self.assertIn("合意", self.finish(path, expected=1))

    def test_pending_decision_needs_the_matching_handoff_and_an_existing_ledger_item(self):
        self.event("Q-086", "register", {"作業 ID": "inventory", "発生フェーズ": PHASE,
                   "判断区分": "開発判断", "決定責任者": "在庫担当", "確認事項": "在庫保管",
                   "判定工程": "detailed-design", "判定時点": "着手前"})
        path = self.document(sources=(SOURCE, PENDING), handoffs=((*HANDOFF[:3], "Q-086"),))
        self.assertIn("Q-085", self.check(path, expected=1))
        self.assertIn("Q-085", self.finish(path, expected=1))
        path = self.document(sources=(SOURCE, PENDING), handoffs=(HANDOFF,))
        self.check(path)
        self.assertIn("Q-085", self.finish(path, expected=1))
        self.event("Q-085", "register", {"作業 ID": "notify", "発生フェーズ": PHASE,
                   "判断区分": "開発判断", "決定責任者": "設計担当", "確認事項": "通知方式",
                   "判定工程": "detailed-design", "判定時点": "完了前"})
        self.assertIn("通過", self.finish(path))

    def test_pending_decision_due_during_requirements_review_holds_completion(self):
        self.event("Q-085", "register", {"作業 ID": "notify", "発生フェーズ": PHASE,
                   "判断区分": "顧客判断", "決定責任者": "業務担当", "確認事項": "通知先に関する同意",
                   "判定工程": PHASE, "判定時点": "完了前"})
        path = self.document(sources=(SOURCE, PENDING), handoffs=(HANDOFF,))
        self.check(path)
        self.assertIn("未照会", self.finish(path, expected=1))

    def register_notification(self, ticket):
        self.event(ticket, "register", {"作業 ID": "notify", "発生フェーズ": PHASE,
                   "判断区分": "顧客判断", "決定責任者": "業務担当", "確認事項": "通知の採否",
                   "判定工程": "detailed-design", "判定時点": "完了前"})

    def decide_notification(self, ticket):
        self.event(ticket, "decide", {"確認先": "業務責任者", "回答・決定内容": "取消通知は今回の対象外。",
                   "判断根拠・参照先": "運用会議で既存の通知を継続すると決定。"}, "--answer-quote", "取消は既存の通知で継続してください。")

    def test_closed_decision_requires_updating_the_pending_original_item(self):
        self.register_notification("Q-085")
        self.decide_notification("Q-085")
        source = self.root / "docs/requirements.md"
        source.write_text(source.read_text(encoding="utf-8").replace("受付画面の制作とAPI実装は別の依頼",
                          "取消通知は今回の対象外。受付画面の制作とAPI実装は別の依頼"), encoding="utf-8")
        self.event("Q-085", "reflect", {"反映先": "docs/requirements.md#対象外（該当時）", "反映確認・証跡": "対象外の欄で取消通知を確認"},
                   "--evidence", source)
        path = self.document(sources=(SOURCE, PENDING), handoffs=(HANDOFF,))
        result = self.finish(path, expected=1)
        self.assertIn("Q-085", result)
        self.assertIn("反映", result)
        status = self.command("uv", "run", self.scripts / "check_phase_gate.py", "status",
                              "--work-id", "booking-production")
        self.assertIn("反映", status)
        self.assertNotIn("保留要因を解消", status)

        self.register_notification("Q-086")
        remaining = "Q-085、Q-086"
        path = self.document(sources=(SOURCE, (*PENDING[:3], remaining)),
                             handoffs=((*HANDOFF[:3], remaining),))
        self.assertIn("通過", self.finish(path))

    def test_exclusion_supported_only_by_a_ticket_requires_a_recorded_decision(self):
        exclusion = ("予約業務責任者", "原依頼 §3 通知", "対象外（現在の手動運用を継続）",
                     "課題管理表 [Q-085](issue-log.md)")
        path = self.document(sources=(SOURCE, exclusion))
        self.assertIn("Q-085", self.finish(path, expected=1))
        self.register_notification("Q-085")
        self.assertIn("Q-085", self.finish(path, expected=1))
        self.decide_notification("Q-085")
        self.assertIn("通過", self.finish(path))
        self.event("Q-085", "reopen", {}, "--reason", "対象外と判断した根拠を再確認する。")
        self.event("Q-085", "decide", {"確認先": "業務責任者", "回答・決定内容": "取消通知は今回の対象外。",
                   "判断根拠・参照先": "<!-- 出所欠落 -->"}, "--answer-quote", "取消通知は対象外です。", expected=1)
        self.assertIn("Q-085", self.finish(path, expected=1))

    def test_reopening_the_only_exclusion_evidence_holds_status_and_downstream_entry(self):
        self.register_notification("Q-085")
        self.decide_notification("Q-085")
        source = ("予約業務責任者", "原依頼 §3 通知", "対象外（現行の通知を継続）",
                  "課題管理表 [Q-085](issue-log.md) の決定記録")
        path = self.document(sources=(SOURCE, source))
        work, downstream = "booking-scope", "basic-design"
        scope = f"{PHASE},{downstream}"
        self.gate(work, PHASE, "start", "--scope", scope, "--mode", "production")
        finish = ("--document", path, "--evidence", path, "--review", "confirmed")
        self.assertIn("通過", self.gate(work, PHASE, "finish", *finish))
        gate = self.scripts / "check_phase_gate.py"
        self.register_notification("Q-086")
        self.decide_notification("Q-086")
        self.event("Q-086", "reopen", {}, "--reason", "関連しない通知規程の再検討")
        self.assertIn(f"{PHASE} 通過", self.command("uv", "run", gate, "status", "--work-id", work))

        self.event("Q-085", "reopen", {}, "--reason", "通知方針を見直す")
        status = self.command("uv", "run", gate, "status", "--work-id", work)
        start = subprocess.run(["uv", "run", gate, "start", "--work-id", work, "--phase", downstream,
                                "--scope", scope, "--mode", "production"], cwd=self.root, env=self.env,
                               capture_output=True, encoding="utf-8", timeout=60)
        result = status + start.stdout + start.stderr
        self.assertEqual((f"{PHASE} 保留" in status, start.returncode), (True, 1), result)
        self.assertIn("Q-085", start.stdout)

        source = (*source[:3], "2026/11/20 合意議事録 §2、参考 Q-085")
        self.document(sources=(SOURCE, source))
        self.assertIn("通過", self.gate(work, PHASE, "finish", *finish))
        self.assertIn("着手可", self.gate(work, downstream, "start", "--scope", scope, "--mode", "production"))

    def test_ledger_evidence_for_an_exclusion_ignores_unrelated_decisions(self):
        self.register_notification("Q-085")
        self.decide_notification("Q-085")
        source = ("運用担当", "規程 §3 通知", "対象外（既存運用を継続）", "Q-085")
        path = self.document(sources=(SOURCE, source))
        work = "ledger-evidence"
        self.gate(work, PHASE, "start", "--scope", PHASE, "--mode", "production")
        self.gate(work, PHASE, "finish", "--document", path, "--evidence", self.log, "--review", "confirmed")
        self.register_notification("Q-086")
        status = self.command("uv", "run", self.scripts / "check_phase_gate.py", "status", "--work-id", work)
        self.assertIn(f"{PHASE} 通過", status)

    def test_older_saved_requirement_status_is_read_without_rewriting_its_history(self):
        path = self.document()
        self.finish(path)
        database = self.root / ".compass/records/phase-gates.sqlite3"
        with closing(sqlite3.connect(database)) as db, db:
            original = json.loads(db.execute("SELECT value FROM phase_gates").fetchone()[0])
            original.pop("exclusion_decisions", None)
            legacy = json.dumps(original, ensure_ascii=False)
            db.execute("UPDATE phase_gates SET value=?", (legacy,))
        status = self.command("uv", "run", self.scripts / "check_phase_gate.py", "status",
                              "--work-id", "booking-production")
        self.assertIn(f"{PHASE} 通過", status)
        with closing(sqlite3.connect(database)) as db:
            self.assertEqual(db.execute("SELECT value FROM phase_gates").fetchone()[0], legacy)
