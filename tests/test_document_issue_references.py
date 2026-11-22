"""Only declared handoffs in a phase document bind that review to a ledger ticket."""

from test_decision_workflow import InstalledBookingProject


class DocumentIssueReferenceTests(InstalledBookingProject):
    phase = "requirements-definition"

    def finish_handoff(self, cell, expected):
        path = self.root / "docs/requirements.md"
        with path.open("a", encoding="utf-8") as doc:
            doc.write("\n## 未確定事項と依存関係（補足）\n\n"
                      "| 項目 | 影響する要件・条件 | 確認が必要な内容 | 課題 ID・参照先 |\n"
                      "| --- | --- | --- | --- |\n"
                      f"| 取消通知 | R-12 | 次工程で通知方式を決定する。 | {cell} |\n")
        self.gate("cancel", self.phase, "start", "--scope", self.phase, "--mode", "production")
        return self.gate("cancel", self.phase, "finish", "--document", path, "--evidence", path,
                         "--review", "confirmed", expected=expected)

    def register_handoff(self, due):
        self.event("Q-085", "register", {"作業 ID": "notify", "発生フェーズ": self.phase,
                   "判断区分": "開発判断", "決定責任者": "設計担当", "確認事項": "通知方式",
                   "判定工程": due, "判定時点": "完了前"})

    def test_missing_named_ledger_record_holds_the_dependent_review(self):
        self.assertIn("Q-085", self.finish_handoff("Q-085", expected=1))

    def test_future_handoff_exists_but_its_decision_is_not_due(self):
        self.register_handoff("detailed-design")
        self.assertIn("通過", self.finish_handoff("[Q-085](handoff.md) <!-- Q-999 -->", expected=0))

    def test_cross_work_dependency_due_in_this_phase_holds_until_resolved(self):
        self.register_handoff(self.phase)
        self.assertIn("Q-085", self.finish_handoff("Q-085", expected=1))

    def test_investigation_reads_visible_ids_from_the_handoff_column_only(self):
        doc = self.root / "docs/investigation.md"
        doc.write_text("# 調査報告書\n\n## 未確認事項（補足）\n\n"
                       "| 未確認事項 | 確認できていない理由 | 判断への影響 | 次の確認・課題 ID（該当時） |\n"
                       "|---|---|---|---|\n"
                       "| Q-111 の例 | 資料待ち | 次の設計 | [Q-085](docs/Q-999.md)、Q-086 |\n",
                       encoding="utf-8")
        check = ("import sys; from pathlib import Path; sys.path.insert(0, sys.argv[1]); "
                 "from check_document import read_sections, issue_references; "
                 "print(sorted(issue_references('investigation', [read_sections(Path(sys.argv[2]))])))")
        out = self.command("uv", "run", "--with", "markdown-it-py==4.0.0", "python", "-B", "-c",
                           check, self.scripts, doc)
        self.assertEqual(out.strip(), "['Q-085', 'Q-086']")
