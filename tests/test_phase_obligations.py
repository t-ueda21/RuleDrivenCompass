"""Phase obligations captured in ordinary project documents are part of the normal gate."""

import hashlib
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest

from test_decision_workflow import InstalledBookingProject, ROOT


RESERVATION = "IF-01 予約APIがタイムアウトした場合は再試行する。上限回数・間隔は詳細設計で確定する。"
SCRIPTS = ROOT / "plugins/compass/skills/compass-setup/assets/compass/documents/scripts"
PHASES = (
    ("investigation", "調査"), ("requirements-definition", "要件定義"), ("basic-design", "基本設計"),
    ("detailed-design", "詳細設計"), ("implementation", "実装"), ("unit-testing", "単体試験"),
    ("integration-testing", "結合試験"), ("system-testing", "総合試験"), ("release", "リリース"),
)


class InstalledPhaseObligationsTests(InstalledBookingProject):
    def test_unregistered_retry_decision_in_signed_input_holds_detailed_design(self):
        original = self.root / "docs/承認済み契約.md"
        original.write_text(RESERVATION, encoding="utf-8")
        doc = self.root / "docs/detailed-design.md"
        work, phase = "retry-policy", "detailed-design"
        self.gate(work, phase, "start", "--mode", "production", "--scope", phase,
                  "--input-evidence", original)
        result = self.gate(work, phase, "finish", "--document", doc, "--evidence", doc,
                           "--review", "confirmed", expected=1)
        for part in ("保留", original.name, "IF-01", "上限回数", "間隔"):
            self.assertIn(part, result)

    def test_standalone_gate_resolves_the_formal_book_and_spec_id_without_an_input_flag(self):
        phase = "detailed-design"
        doc = self.root / "docs/detailed-design.md"
        basic = self.root / "docs/basic-design.md"
        self.gate("original", phase, "start", "--mode", "production", "--scope", phase)
        self.assertIn("通過", self.gate("original", phase, "finish", "--document", doc, "--evidence", doc,
                                    "--review", "confirmed"))
        with basic.open("a", encoding="utf-8") as f:
            f.write("\n## 引継ぎ\n\n" + RESERVATION)
        self.gate("new-contract", phase, "start", "--mode", "production", "--scope", phase)
        result = self.gate("new-contract", phase, "finish", "--document", doc, "--evidence", doc,
                           "--review", "confirmed", expected=1)
        for part in ("保留", "basic-design.md", "IF-01", "上限回数", "間隔"):
            self.assertIn(part, result)

    def test_retry_interval_inherits_the_shared_modifier_in_the_registered_question(self):
        work, phase = "booking-timeout", "detailed-design"
        design = self.root / "docs/detailed-design.md"
        decision = "上限回数=3回、再試行間隔=1秒、上限到達時=受付失敗"
        with (self.root / "docs/basic-design.md").open("a", encoding="utf-8") as file:
            file.write("\n## 契約の引継ぎ\n\n" + RESERVATION)
        with design.open("a", encoding="utf-8") as file:
            file.write("\n## 通信再試行\n\n" + decision)
        self.event("Q-031", "register", {"作業 ID": work, "発生フェーズ": "basic-design", "判定工程": phase,
                   "判定時点": "完了前", "判断区分": "開発判断", "決定責任者": "設計担当",
                   "確認事項": "予約登録の通信タイムアウト時の再試行の上限回数・間隔", "影響する項目・範囲（補足）": "IF-01"})
        self.event("Q-031", "decide", {"回答・決定内容": decision, "判断根拠・参照先": "予約APIの受付契約 IF-01",
                                      "反映先": "docs/detailed-design.md#通信再試行"})
        self.event("Q-031", "reflect", {"反映確認・証跡": "通信再試行の契約値を照合"}, "--evidence", design)
        self.gate(work, phase, "start", "--mode", "production", "--scope", phase)
        self.assertIn("通過", self.gate(work, phase, "finish", "--document", design, "--evidence", design,
                                     "--review", "confirmed"))


class PhaseObligationsTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        (self.root / "docs").mkdir()
        self.source = "docs/契約.md"
        self.doc = "docs/成果物.md"
        self.write(self.source, RESERVATION)
        self.write(self.doc, "IF-01 の再試行は上限回数3回・間隔5秒とする。")
        sys.path.insert(0, str(SCRIPTS))
        self.addCleanup(sys.path.remove, str(SCRIPTS))
        import phase_obligations
        self.review = phase_obligations.review
        self.module = phase_obligations

    def write(self, name, value):
        (self.root / name).write_text(value, encoding="utf-8")

    def check(self, phase="detailed-design", mode="production", *, source_phase="", rows=None, **options):
        return self.review(self.root, phase, mode, "booking", {self.source: source_phase},
                           [self.doc], rows or {}, **options)

    def decision(self, **fields):
        return {"課題 ID": "Q-037", "作業 ID": "booking", "判定工程": "detailed-design", "状態": "完了",
                "決定責任者": "設計担当", "確認事項": "再試行の上限回数と間隔", "影響する項目・範囲（補足）": "IF-01",
                "回答・決定内容": "上限回数は3回、間隔は5秒", "反映先": self.doc + "#再試行",
                "確認版": json.dumps({self.doc: "a" * 64}, ensure_ascii=False), **fields}

    def test_explicit_deadlines_at_all_production_and_poc_phases(self):
        for phase, japanese in PHASES:
            for mode in (("production", "poc") if phase in {"requirements-definition", "implementation",
                                                           "system-testing"} else ("production",)):
                with self.subTest(phase=phase, mode=mode):
                    self.write(self.source, f"ID-40　監査対象は{japanese}で確定する。")
                    _, issues, _ = self.check(phase, mode)
                    self.assertIn("監査対象", " ".join(issues))
                    self.assertIn("ID-40", " ".join(issues))

    def test_next_phase_uses_the_work_scope_and_prototype_order(self):
        self.write(self.source, "# 要件定義書\n\n次工程で配信方式を決定する。")
        scope = ("requirements-definition", "implementation", "system-testing")
        for mode in ("production", "poc"):
            with self.subTest(mode=mode):
                self.assertFalse(self.check("requirements-definition", mode, scope=scope)[1])
                self.assertIn("配信方式", " ".join(self.check("implementation", mode, scope=scope)[1]))
        self.assertFalse(self.check("requirements-definition", "poc")[1])
        self.assertTrue(self.check("implementation", "poc")[1])

    def test_entry_only_stops_for_a_start_deadline(self):
        self.assertFalse(self.check(point="start")[1])
        self.write(self.source, "IF-01 上限回数は詳細設計の着手前に確定する。")
        self.assertTrue(self.check(point="start")[1])
        self.assertTrue(self.check(point="finish")[1])

    def test_exposes_only_the_due_unresolved_subjects_for_the_completion_report(self):
        self.write(self.source, RESERVATION + "OPS-02 復旧条件はリリースで確定する。")
        subjects = []
        self.check(unresolved=subjects)
        self.assertEqual(subjects, ["上限回数・間隔"])
        subjects.clear()
        self.check(rows={"Q-037": self.decision()}, unresolved=subjects)
        self.assertEqual(subjects, [])

    def test_unnumbered_signed_source_binds_by_origin_and_complete_subject(self):
        row = self.decision()
        ids, issues, _ = self.check(rows={"Q-037": row})
        self.assertEqual(ids, {"Q-037"})
        self.assertEqual(issues, [])
        self.assertEqual((self.root / self.source).read_text(encoding="utf-8"), RESERVATION)
        for change in ({"確認事項": "再試行全般"}, {"確認事項": "再試行の上限回数"},
                       {"影響する項目・範囲（補足）": "IF-010"}, {"作業 ID": "other"},
                       {"判定工程": "release"}, {"確認版": json.dumps({"docs/unrelated.md": "a" * 64})}):
            with self.subTest(change=change):
                self.assertTrue(self.check(rows={"Q-037": {**row, **change}})[1])

    def test_explicit_ticket_must_cover_real_subject_and_its_recorded_origin(self):
        self.write(self.source, "Q-037 " + RESERVATION)
        for change in ({"確認事項": "定休日"}, {"影響する項目・範囲（補足）": "IF-02"}):
            with self.subTest(change=change):
                ids, issues, _ = self.check(rows={"Q-037": self.decision(**change)})
                self.assertIn("Q-037", ids)
                self.assertTrue(issues)

    def test_ambiguity_requires_explicit_link_in_the_submitted_document(self):
        rows = {"Q-037": self.decision(), "Q-038": self.decision(**{"課題 ID": "Q-038"})}
        _, issues, _ = self.check(rows=rows)
        self.assertIn("Q-037", " ".join(issues))
        self.assertIn("Q-038", " ".join(issues))
        self.write(self.doc, "IF-01 Q-038 上限回数は3回、間隔は5秒。")
        ids, issues, _ = self.check(rows=rows)
        self.assertEqual(ids, {"Q-038"})
        self.assertFalse(issues)

    def test_a_matched_ticket_is_not_silently_replaced_on_retry(self):
        pending = self.decision(**{"状態": "確認待ち"})
        ids, _, saved = self.check(rows={"Q-037": pending})
        self.assertEqual(ids, {"Q-037"})
        substitute = self.decision(**{"課題 ID": "Q-038"})
        ids, problems, _ = self.check(rows={"Q-038": substitute}, retained=saved)
        self.assertIn("Q-037", ids)
        self.assertIn("Q-037", " ".join(problems))

    def test_bare_open_statement_in_output_is_retained_until_reflected(self):
        self.write(self.source, "承認済み契約 v1")
        self.write(self.doc, "IF-01 上限回数・間隔は未確定。")
        _, first, saved = self.check()
        self.assertIn("未確定", " ".join(first))
        self.write(self.doc, "設計レビュー済み。")
        retained = json.loads(json.dumps(saved))
        self.assertTrue(self.check(retained=retained)[1])
        self.write(self.doc, "IF-01 Q-037 上限回数は3回、間隔は5秒。")
        rows = {"Q-037": self.decision()}
        self.assertFalse(self.check(retained=retained, rows=rows)[1])
        self.write(self.doc, "IF-01 上限回数・間隔は後で決定する。")
        self.assertTrue(self.check(retained=retained, rows=rows)[1])

    def test_without_origin_id_use_the_exact_source_path_and_subject(self):
        self.write(self.source, "タイムアウト時間は詳細設計で確定する。")
        row = self.decision(**{"確認事項": "タイムアウト時間", "影響する項目・範囲（補足）": self.source})
        self.assertFalse(self.check(rows={"Q-037": row})[1])
        row["影響する項目・範囲（補足）"] = "old/" + self.source
        self.assertTrue(self.check(rows={"Q-037": row})[1])

    def test_links_retain_the_visible_id_and_drop_examples_literals_and_history(self):
        fence = chr(96) * 3
        self.write(self.source, "# 基本設計書\n\n> IF-01 上限回数は詳細設計で確定する。\n"
                   f"\n{fence}powershell\necho 上限回数は詳細設計で確定する。\n{fence}\n\n"
                   "画面に「審査は保留」と表示する。予約ステータスは保留。\n"
                   "例：通知方式は詳細設計で確定する。\n\n## 変更履歴\n\n上限回数は詳細設計で確定する。\n"
                   "\n## 正式な仕様\n\n過去には「上限回数は詳細設計で確定する」と記載した。\n"
                   "承認後の回数は3回。間隔は確定済み。\n\n## 試験ケース（必須）\n\n"
                   "| ケース | 手順 | 期待結果 |\n|---|---|---|\n"
                   "| T-01 | 上限回数は詳細設計で確定する。 | 保留 |")
        self.assertFalse(self.check()[1])
        self.write(self.source, "[Q-037](archive/Q-099.md) <!-- Q-999 --> " + RESERVATION)
        ids, _, _ = self.check(rows={"Q-037": self.decision()})
        self.assertEqual(ids, {"Q-037"})

    def test_structured_decision_table_covers_custom_terms_and_start_timing(self):
        self.write(self.source, "# 合意事項\n\n## 工程で確定する事項（補足）\n\n"
                   "| 確定対象 | 判定工程 | 元仕様 ID・参照先 | 課題 ID（該当時） |\n|---|---|---|---|\n"
                   "| 再計測の基準 | 結合試験の着手前 | IF-04 | Q-040 |\n"
                   "| 輸出条件 | リリース | EX-02 | Q-042 |")
        ids, issues, kept = self.check("integration-testing", point="start")
        self.assertEqual(ids, {"Q-040"})
        self.assertIn("再計測の基準", " ".join(issues))
        self.assertNotIn("Q-042", " ".join(issues))
        self.write(self.source, "承認済み。")
        self.assertIn("輸出条件", " ".join(self.check("release", retained=kept)[1]))

    def test_retained_records_are_native_json_values(self):
        records = self.check()[2]
        self.assertEqual(records, json.loads(json.dumps(records)))

    def test_named_dimensions_must_each_receive_an_approved_value(self):
        for answer in ("最大3回", "上限回数と間隔について、上限回数を3回とする", "上限回数は3回、間隔は後日検討"):
            with self.subTest(answer=answer):
                rows = {"Q-037": self.decision(**{"回答・決定内容": answer})}
                self.assertTrue(self.check(rows=rows)[1])
        rows = {"Q-037": self.decision(**{"回答・決定内容": "最大3回、間隔1秒"})}
        self.assertFalse(self.check(rows=rows)[1])

    def test_count_and_interval_accept_both_word_orders_and_common_list_separators(self):
        for source_field in ("上限回数", "回数"):
            self.write(self.source, f"IF-01 再試行する。{source_field}・間隔は詳細設計で確定する。")
            for separator in ("、", "・"):
                with self.subTest(field=source_field, separator=separator):
                    rows = {"Q-037": self.decision(**{"確認事項": source_field + "・間隔",
                                                      "回答・決定内容": "最大3回" + separator + "1秒間隔"})}
                    self.assertFalse(self.check(rows=rows)[1])
                    rows["Q-037"]["回答・決定内容"] = "通知の上限回数は3回、1秒間隔"
                    self.assertTrue(self.check(rows=rows)[1])

    def test_only_the_direct_modifier_of_an_enumeration_can_qualify_a_later_field(self):
        for question, valid in (("予約登録の通信タイムアウト時の再試行の上限回数・間隔", "再試行間隔"),
                                ("送信時の接続の上限回数と間隔", "接続間隔")):
            for label in (valid, "監視間隔", "試行間隔", "予約登録間隔"):
                with self.subTest(question=question, label=label):
                    row = self.decision(**{"確認事項": question,
                                            "回答・決定内容": "上限回数=3回、" + label + "=1秒、上限到達時=受付失敗"})
                    self.assertEqual(not self.check(rows={"Q-037": row})[1], label == valid)

    def test_a_single_decision_allows_a_value_but_not_an_assignment_to_another_key(self):
        self.write(self.source, "BUS-01 通知先は要件定義で確定する。")
        row = self.decision(**{"判定工程": "requirements-definition", "影響する項目・範囲（補足）": "BUS-01",
                                "確認事項": "通知先", "回答・決定内容": "再起動回数=4回"})
        self.assertTrue(self.check("requirements-definition", rows={"Q-037": row})[1])
        for answer in ("申請者", "通知先=申請者"):
            row["回答・決定内容"] = answer
            self.assertFalse(self.check("requirements-definition", rows={"Q-037": row})[1])
        self.write(self.source, "BUS-01 採用可能な月額費用は要件定義で確定する。")
        row.update({"確認事項": "採用可能な月額費用", "回答・決定内容": "月額費用は500円以下。"})
        self.assertFalse(self.check("requirements-definition", rows={"Q-037": row})[1])

    def test_verified_original_must_be_a_deliverable_or_its_referenced_attachment(self):
        original = "contracts/正式仕様.md"
        (self.root / "contracts").mkdir()
        self.write(original, "## 再試行\n上限回数は3回、間隔は5秒")
        row = self.decision(**{"確認版": json.dumps({self.doc: "x", original: "y"}), "反映先": original + "#再試行"})
        self.assertTrue(self.check(rows={"Q-037": row})[1])
        self.write(self.doc, "IF-01 の確定仕様は[再試行設定](../contracts/正式仕様.md#再試行)を参照する。")
        self.assertFalse(self.check(rows={"Q-037": row})[1])

    def test_excluded_earlier_phase_does_not_hide_an_overdue_input(self):
        self.write(self.source, "# 基本設計書\n\nIF-01 再試行間隔は詳細設計で確定する。")
        self.assertIn("再試行間隔", " ".join(self.check("implementation", scope=("implementation",))[1]))
        self.write(self.source, "IF-01 再試行間隔はリリースで確定する。")
        self.assertFalse(self.check("implementation", scope=("implementation",))[1])

    def test_future_deadline_and_other_spec_on_one_line_stay_separate(self):
        self.write(self.source, "IF-02 通知方式はリリースで確定する。IF-01 上限回数・間隔は詳細設計で確定する。")
        row = self.decision(**{"影響する項目・範囲（補足）": "IF-02"})
        self.assertTrue(self.check(rows={"Q-037": row})[1])

    def test_markdown_headings_examples_strings_and_commands_are_not_decisions(self):
        self.write(self.source, "## 引用\nIF-01 上限回数は詳細設計で確定する。\n"
                   "## 旧仕様\n間隔は詳細設計で確定する。\n"
                   "## 正式仕様\n取消期限を詳細設計で決定する場合、承認者を表示する。\n"
                   "予約を受理できない場合、予約は保留とする。\n"
                   "過去は上限回数が未確定。現在は3回とする。\n"
                   "入力例：間隔は詳細設計で確定する。\n")
        self.assertFalse(self.check()[1])

    def test_follow_only_project_local_normative_links_including_nested_inputs(self):
        self.write(self.doc, "# 詳細設計書\n\n## 設計対象と参照資料（必須）\n\n"
                   "| 記録項目 | 内容 |\n|---|---|\n"
                   "| 対応する基本設計書の版・参照先 | [承認済み契約](契約.md#設計) |\n"
                   "| 対象部品・機能 | [操作例](別案件.md) |\n\n"
                   "## 変更履歴\n\n[旧版](旧版.md)\n")
        self.write(self.source, "## 入力資料\n\n[利用部門の依頼](<要望 メモ.txt>)\n"
                   "[公開仕様](https://example.com/外部.md)\n[同じ資料](#設計)\n"
                   "[循環](成果物.md)\n")
        self.write("docs/要望 メモ.txt", "予約処理の上限を決定する。")
        self.write("docs/別案件.md", "## 参照資料\n\n[未使用](消失.md)")
        versions, issues = self.module.referenced_inputs(self.root, [self.doc])
        self.assertFalse(issues)
        self.assertEqual(versions, {name: hashlib.sha256((self.root / name).read_bytes()).hexdigest()
                                    for name in (self.source, "docs/要望 メモ.txt")})

    def test_raw_source_values_must_resolve_unambiguously(self):
        self.write("契約.md", "案件ルートの別資料")
        self.write(self.doc, "## 対応する仕様\n\n"
                   "| 対象 | 仕様・判定条件の参照先 |\n|---|---|\n| IF-01 | 契約.md |\n")
        _, issues = self.module.referenced_inputs(self.root, [self.doc])
        self.assertIn("複数", " ".join(issues))
        self.write(self.doc, "## 対応する仕様\n\n"
                   "| 対象 | 仕様・判定条件の参照先 |\n|---|---|\n| IF-01 | ./契約.md |\n")
        self.assertEqual(set(self.module.referenced_inputs(self.root, [self.doc])[0]), {self.source})
        self.write(self.doc, "## 参照資料\n\n[旧契約](missing.md)\n[案件外](../../別案件/手順.md)")
        _, issues = self.module.referenced_inputs(self.root, [self.doc])
        for word in ("missing.md", "別案件"):
            self.assertIn(word, " ".join(issues))

    def test_book_reference_needs_a_current_definition_in_a_standard_file_in_the_same_directory(self):
        self.write(self.doc, "# 詳細設計書\n\n## 設計対象と参照資料（必須）\n\n"
                   "| 記録項目 | 内容 |\n|---|---|\n| 対応する基本設計書の版・参照先 | v1.0／IF-01 予約登録 |\n")
        declaration = ("# 基本設計書\n\n## 要素間の契約（補足）\n\n| 契約 ID・項目名 | 仕様 |\n"
                       "|---|---|\n| IF-01 予約登録 | 登録を受理する |\n")
        self.write("docs/basic-design.md", declaration.replace("IF-01 ", "IF-010 "))
        self.write("docs/基本設計書.md", declaration.replace("要素間の契約（補足）", "変更・レビュー履歴（補足）"))
        (self.root / "other").mkdir()
        self.write("other/basic-design.md", declaration)
        self.write("docs/別案件の資料.md", declaration)
        self.assertEqual(self.module.referenced_inputs(self.root, [self.doc]), ({}, []))

        self.write("docs/basic-design.md", declaration)
        versions, errors = self.module.referenced_inputs(self.root, [self.doc])
        self.assertFalse(errors)
        self.assertEqual(set(versions), {"docs/basic-design.md"})
        self.write("docs/基本設計書.md", declaration)
        _, errors = self.module.referenced_inputs(self.root, [self.doc])
        for part in ("IF-01", "複数", "基本設計書.md", "basic-design.md"):
            self.assertIn(part, " ".join(errors))
        self.write(self.doc, "## 入力資料\n\n[基本設計書 IF-01](basic-design.md)\n")
        self.assertEqual(set(self.module.referenced_inputs(self.root, [self.doc])[0]), {"docs/basic-design.md"})

    def test_future_decision_on_the_same_subject_cannot_replace_the_due_result(self):
        rows = {"Q-037": self.decision()}
        done = "IF-01 Q-037 上限回数は3回、間隔は5秒。\n"
        for declaration in ("IF-01 間隔は実装で決定する。", "IF-01 間隔は次工程に引き継ぐ。"):
            with self.subTest(declaration=declaration):
                self.write(self.doc, done + declaration)
                self.assertTrue(self.check(rows=rows)[1])
        self.write(self.doc, done + "IF-01 間隔は単体試験で検証する。")
        self.assertFalse(self.check(rows=rows)[1])

    def test_subject_from_another_cell_and_wrapped_prose_is_not_lost(self):
        for content in ("| 確認事項 | 関連する契約 | 対応予定 |\n|---|---|---|\n| 上限回数・間隔 | IF-01 | 詳細設計で確定する。 |",
                        "IF-01 上限回数・間隔は\n詳細設計で確定する。"):
            with self.subTest(content=content):
                self.write(self.source, content)
                _, problems, keep = self.check()
                self.assertTrue(keep)
                self.assertIn("上限回数・間隔", " ".join(problems))

    def test_obligations_in_instructions_and_wrapped_paragraphs_hold_the_named_gate(self):
        for clause in ("詳細設計では、再試行の上限回数と間隔を明記すること。",
                       "再試行の上限回数と間隔を詳細設計書に記載すること。",
                       "上限回数・間隔は詳細設計で\n確定する。",
                       "詳細設計の必須決定事項は、再試行の上限回数と間隔。",
                       "詳細設計の完了までに、再試行の上限回数と間隔を決めてください。"):
            with self.subTest(clause=clause):
                self.write(self.source, "IF-01 " + clause)
                _, problems, records = self.check()
                self.assertTrue(problems)
                self.assertIn("上限回数", records[0]["subject"])
                self.assertIn("間隔", records[0]["subject"])

    def test_relative_deadline_when_producing_phase_is_outside_the_registered_scope(self):
        self.write(self.source, "# 要件定義書\n\n保守方法は次工程で決定する。")
        _, issues, records = self.check("implementation", source_phase="requirements-definition",
                                        scope=("implementation", "system-testing"))
        self.assertTrue(issues)
        self.assertEqual(records[0]["phase"], "implementation")

    def test_last_phase_cannot_leave_a_decision_to_a_nonexistent_next_phase(self):
        self.write(self.source, "プロジェクトの承認済み条件")
        for phase, mode in (("release", "production"), ("system-testing", "poc")):
            with self.subTest(phase=phase):
                self.write(self.doc, "OPS-02 復旧基準は次工程で確定する。")
                self.assertIn("復旧基準", " ".join(self.check(phase, mode, scope=(phase,))[1]))
                self.write(self.doc, "OPS-02 復旧基準=未確定")
                self.assertIn("復旧基準", " ".join(self.check(phase, mode, scope=(phase,))[1]))

    def test_plain_reference_in_a_bullet_and_a_path_anchor_for_an_unnumbered_source(self):
        self.write(self.doc, "## 上流資料\n\n- 契約.md\n")
        versions, issues = self.module.referenced_inputs(self.root, [self.doc])
        self.assertFalse(issues)
        self.assertEqual(set(versions), {self.source})
        self.write(self.source, "## 工程で確定する事項\n"
                   "| 確定対象 | 判定工程 | 元仕様 ID・参照先 | 課題 ID（該当時） |\n|---|---|---|---|\n"
                   "| 受付時間 | 詳細設計 | docs/基準.md | |")
        row = self.decision(**{"確認事項": "受付時間", "影響する項目・範囲（補足）": "docs/基準.md"})
        self.assertFalse(self.check(rows={"Q-037": row})[1])
