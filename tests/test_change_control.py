"""Exercise post-release changes through the regular work ID, gate and status commands."""

import hashlib
import shutil
import unittest
from io import BytesIO
from zipfile import ZipFile

import test_issue_phase_gate
import test_release_publication


AREAS = ("要件・受入条件", "基本設計", "詳細設計・図・DB", "実装・設定", "試験・データ", "利用・運用", "リリース・生成物")


class ChangeControlTests(unittest.TestCase):
    def setUp(self):
        self.release = test_release_publication.ReleasePublicationTests()
        self.release.setUp()
        self.addCleanup(self.release.doCleanups)
        self.root = self.release.project
        self.record = self.root / ".compass/records/changes/C-42.md"
        self.record.parent.mkdir(parents=True)
        self.release_doc = self.release.document(["公開可"])
        self.write("design.md", "v1: 受付時に一件登録する")
        self.rows = {area: [] for area in AREAS}
        self.rows["基本設計"] = [["更新", "design.md", "B-01 受付の重複応答", "照合済み [確認ログ](run.log)"]]

    def write(self, name, value):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(value, encoding="utf-8")
        return path

    def record_change(self, *, path=None, version="v1", work="C-42"):
        lines = [
            "## 変更概要", "", "| 作業 ID | 現行リリース版 | 変更内容 |", "| --- | --- | --- |",
            f"| {work} | {version} | 重複応答を追加する |", "", "## 変更影響", "",
            "| 分類 | 判定 | 対象ファイル | 該当箇所・理由 | 確認結果・証跡 |", "| --- | --- | --- | --- | --- |",
        ]
        for area, rows in self.rows.items():
            for row in rows or [["影響なし", "", "既存の受付契約で処理できる", ""]]:
                lines.append("| " + " | ".join((area, *row)) + " |")
        (path or self.record).write_text("\n".join(lines) + "\n", encoding="utf-8")

    def gate(self, command, *args, expected=0, work="C-42"):
        code, output = self.release.command("check_phase_gate.py", command, "--work-id", work, *args)
        self.assertEqual(code, expected, output)
        return output

    def start(self, *args, phase="release", scope="release", mode="independent", expected=0, work="C-42"):
        return self.gate("start", "--phase", phase, "--scope", scope, "--mode", mode, *args,
                         expected=expected, work=work)

    def finish(self, *args, phase="release", document="release.md", expected=0):
        return self.gate("finish", "--phase", phase, "--document", document, "--evidence", "run.log",
                         "--review", "confirmed", *args, expected=expected)

    def test_delivered_manual_is_not_an_implicit_source_of_phase_decisions(self):
        self.rows["利用・運用"] = [
            ["追加", "manual.md", "保留時の操作マニュアルを配布", "内容を照合 [証跡](run.log)"],
        ]
        self.record_change()
        self.start()
        self.write("design.md", "B-01 重複時は既存の受付IDを返す。")
        self.write("manual.md", "# 操作マニュアル\n\n受付後、回答に依存する作業は保留。\n")
        self.assertIn("公開可否 公開可", self.finish())
        self.assertIn("公開可否 公開可", self.gate("status"))
        self.assertIn("回答に依存する作業", self.finish("--evidence", "manual.md", expected=1))
        self.assertIn("公開可否 保留", self.gate("status"))

    def test_default_record_holds_unchanged_design_and_rechecks_accepted_files(self):
        self.record_change()
        self.start()
        self.assertIn("design.md", self.finish(expected=1))
        self.write("design.md", "B-01 重複済み受付には既存受付IDを返す")
        self.start()  # A restart cannot replace the initial, released baseline.
        self.assertIn("公開可否 公開可", self.finish())
        self.write("design.md", "別機能を追加")
        status = self.gate("status")
        self.assertIn("design.md", status)
        self.assertIn("公開可否 保留", status)
        self.write("design.md", "v1: 受付時に一件登録する")
        self.assertIn("design.md", self.finish(expected=1))

    def test_missing_or_invalid_declaration_survives_restart_without_flag(self):
        self.assertIn("C-42.md", self.start("--post-release", expected=1))
        self.assertIn("C-42.md", self.start(expected=1))
        self.record_change(work="OTHER")
        self.assertIn("作業 ID", self.start(expected=1))
        self.record_change(version="未確認")
        self.assertIn("現行リリース版", self.start(expected=1))
        self.rows.pop("利用・運用")
        self.record_change()
        self.assertIn("利用・運用", self.start(expected=1))
        self.rows["利用・運用"] = [["影響なし", "", "", ""]]
        self.record_change()
        self.assertIn("理由", self.start(expected=1))
        self.rows["利用・運用"] = []
        self.record_change()
        self.start()
        self.record.unlink()
        self.assertIn("C-42.md", self.finish(expected=1))
        self.assertIn("C-42.md", self.start(expected=1))

    def test_missing_and_new_targets_deletions_and_handling_a_replaced_record(self):
        other = self.root / "ticket-notes.md"
        self.rows["基本設計"] = [["更新", "typo.md", "応答コード更新", "反映 [証跡](run.log)"]]
        self.record_change(path=other)
        self.assertIn("typo.md", self.start("--change-record", other.name, expected=1))
        self.rows["基本設計"] = [["追加", "next.md", "新しい応答仕様", "反映 [証跡](run.log)"]]
        self.rows["利用・運用"] = [["削除", "old.md", "旧手順を廃止", "廃止を確認 [記録](run.log)"]]
        self.write("old.md", "旧版")
        self.record_change(path=other)
        self.start()
        self.assertIn("next.md", self.finish(expected=1))
        self.rows["基本設計"].clear()
        self.record_change(path=other)
        self.assertIn("next.md", self.finish(expected=1))
        self.assertIn("next.md", self.start(expected=1))
        self.rows["基本設計"] = [["追加", "next.md", "新しい応答仕様", "反映 [証跡](run.log)"]]
        self.record_change(path=other)
        self.start()  # The failed entry must be checked again after the original row is restored.
        self.write("next.md", "新しい応答仕様")
        self.assertIn("old.md", self.finish(expected=1))
        (self.root / "old.md").unlink()
        self.finish()
        self.write("old.md", "復活した旧手順")
        self.assertIn("old.md", self.gate("status"))

    def test_finish_requires_visible_result_and_real_evidence_for_each_target(self):
        row = self.rows["基本設計"][0]
        row[-1] = ""
        self.record_change()
        self.start()
        self.write("design.md", "重複応答を返す")
        for result in ("確認済み", "未確認 [記録](run.log)", "[証跡](run.log)", "比較済み [証跡](missing.md)"):
            with self.subTest(result=result):
                row[-1] = result
                self.record_change()
                self.assertIn("design.md", self.finish(expected=1))
        row[-1] = "変更後の応答を確認 [記録](review.md)"
        self.write("review.md", "B-01 同じIDを返す")
        self.record_change()
        self.finish()
        self.write("review.md", "再確認が必要")
        self.assertIn("review.md", self.gate("status"))

    def design_fixture(self):
        phase = "detailed-design"
        tests = test_issue_phase_gate.IssueGateTests()
        tests.setUp()
        self.addCleanup(tests.doCleanups)
        shutil.copytree(tests.project / "figures", self.root / "figures")
        for source in (tests.design, tests.project / "database-design.md"):
            shutil.copy2(source, self.root / source.name)
        return phase

    def test_intermediate_phase_checks_its_documents_and_preserves_later_review_edits(self):
        phase = self.design_fixture()
        self.rows["基本設計"].clear()
        self.rows["詳細設計・図・DB"] = [["更新", "design.md", "D-01 受付手順", "比較済み [証跡](run.log)"]]
        self.rows["利用・運用"] = [["追加", "manual.md", "利用者手順", ""]]
        self.record_change()
        scope = phase + ",release"
        self.start(phase=phase, scope=scope, mode="production")
        self.assertIn("design.md", self.finish(phase=phase, document=phase + ".md", expected=1))
        self.write("design.md", "重複時の応答を設計")
        self.finish(phase=phase, document=phase + ".md")
        self.start(scope=scope, mode="production")
        self.assertIn("manual.md", self.finish(expected=1))
        self.write("manual.md", "受付を再送しても既存のIDを表示")
        self.rows["利用・運用"][0][-1] = "操作を確認 [画面記録](run.log)"
        self.record_change()
        self.assertIn("公開可否 公開可", self.finish())
        self.assertIn(phase + " 通過", self.gate("status"))

    def test_later_out_of_scope_work_is_explicitly_handed_off_but_cannot_authorize_release(self):
        phase = self.design_fixture()
        self.rows["基本設計"].clear()
        self.rows["実装・設定"] = [["追加", "src.py", "重複応答を実装", "引継ぎ [C-43](handoff.md)"]]
        self.write("handoff.md", "C-43 で重複応答を実装し、再送を確認する")
        self.record_change()
        self.start(phase=phase, scope=phase, mode="production")
        output = self.finish(phase=phase, document=phase + ".md")
        self.assertIn("変更全体 未完了", output)
        self.assertIn("C-43", self.gate("status"))
        self.record_change(path=self.record.with_name("publish.md"), work="publish")
        self.start(work="publish")
        self.assertIn("C-43", self.gate("finish", "--phase", "release", "--document", "release.md",
                      "--evidence", "run.log", "--review", "confirmed", expected=1, work="publish"))

    def test_ordinary_work_still_passes_after_a_different_release_was_authorized(self):
        self.start()
        self.finish()
        self.assertIn("着手可", self.start(work="separate-work"))

    def test_new_target_requires_its_own_original_without_resetting_previous_targets(self):
        self.record_change()
        self.start()
        self.write("design.md", "新版 B-01")
        self.write("guide.md", "旧版手順")
        self.rows["利用・運用"] = [["更新", "guide.md", "再送手順", "閲覧確認 [証跡](run.log)"]]
        self.record_change()
        self.assertIn("guide.md", self.finish(expected=1))
        self.start()
        self.assertIn("guide.md", self.finish(expected=1))
        self.write("guide.md", "新版手順")
        self.finish()

    def test_verified_distribution_document_selected_as_input_prompts_for_change_control(self):
        section = "## 配布・配備の実績（補足）"
        release = self.release_doc.read_text(encoding="utf-8")
        block = release.split(section, 1)[1].split("##", 1)[0]
        result = "\n\n| 実施した作業 | 配布先・対象環境 | 対象版 | 実施日時・結果 | 証跡の参照先 |\n" \
                 "| --- | --- | --- | --- | --- |\n" \
                 "| 配備 | 本番受付 | v1 | 2026/11/24 15:00 配備完了 | run.log |\n\n"
        self.release_doc.write_text(release.replace(section + block, section + result), encoding="utf-8")
        self.start()
        self.finish()
        self.assertIn("着手可", self.start(work="unrelated"))
        self.assertIn("変更", self.start("--input-evidence", "release.md", work="next", expected=1))

    def test_internal_excel_must_match_the_latest_source_at_release_and_after_reapproval(self):
        self.write(".compass/README.md", "案件")
        self.rows["リリース・生成物"] = [
            ["追加", "books/設計書.xlsx", "納品する設計Excel", "内容照合 [生成元](design.md)"]
        ]
        self.record_change()
        self.start()
        self.write("design.md", "# 設計書\n\nB-01 重複検出\n")
        code, output = self.release.command("export_excel.py", "design.md", "-o", "books/設計書.xlsx")
        self.assertEqual(code, 0, output)
        self.write("design.md", "# 設計書\n\nB-01 重複は同じ受付IDを返す\n")
        self.assertIn("設計書.xlsx", self.finish(expected=1))
        code, output = self.release.command("export_excel.py", "design.md", "-o", "books/設計書.xlsx")
        self.assertEqual(code, 0, output)
        self.finish()
        self.write("design.md", "# 設計書\n\nB-01 重複は既存の受付画面に遷移する\n")
        self.assertIn("公開可否 保留", self.gate("status"))
        self.assertIn("設計書.xlsx", self.finish(expected=1))

    def test_independent_workbook_needs_an_explicit_review_of_source_and_output_hashes(self):
        self.rows["リリース・生成物"] = [
            ["追加", "books/customer.xlsx", "顧客指定の配布書式", "内容を確認 [生成元](design.md)"]
        ]
        self.record_change()
        self.start()
        design = self.write("design.md", "異なる受付ルール")
        output = self.root / "books/customer.xlsx"
        output.parent.mkdir()
        shutil.copyfile(test_release_publication.FRAMEWORK / "workflow/phase/investigation/references/cost-estimate.xlsx", output)
        self.assertIn("customer.xlsx", self.finish(expected=1))
        entry = self.rows["リリース・生成物"][0]
        entry[-1] += " [照合記録](review.md)"
        self.record_change()
        self.write("review.md", "B12に受付の件数。 " + hashlib.sha256(output.read_bytes()).hexdigest())
        self.assertIn("design.md", self.finish(expected=1))
        self.write("review.md", "タイトル!A1 サービス別コスト試算表の表題を確認。\n" +
                   "\n".join(hashlib.sha256(p.read_bytes()).hexdigest() for p in (design, output)))
        self.finish()
        self.write("design.md", "変更後のルール")
        self.assertIn("design.md", self.finish(expected=1))

    def test_discovered_standard_workbook_must_be_listed_or_explicitly_retired(self):
        self.write(".compass/README.md", "案件")
        self.write("design.md", "# 設計書\n\nB-01 受付の設計\n")
        self.write("other.md", "# 他案件\n\n別製品の契約\n")
        for source, output in (("design.md", "納品設計.xlsx"), ("other.md", "他案件.xlsx")):
            code, result = self.release.command("export_excel.py", source, "-o", "books/" + output)
            self.assertEqual(code, 0, result)
        self.record_change()
        held = self.start(expected=1)
        self.assertIn("納品設計.xlsx", held)
        self.assertNotIn("他案件.xlsx", held)
        book = self.root / "books/納品設計.xlsx"
        old = book.read_bytes()
        book.unlink()  # Removing the evidence cannot clear an identified delivery from the checklist.
        self.assertIn("納品設計.xlsx", self.start(expected=1))
        book.write_bytes(old)
        self.rows["リリース・生成物"] = [["影響なし", "books/納品設計.xlsx", "v1サポート専用で次版の納品物から除外", ""]]
        self.record_change()
        self.start()
        self.write("design.md", "# 設計書\n\nB-01 新版の受付設計\n")
        self.finish()

    def test_signed_workbook_listed_as_the_design_itself_still_checks_its_source(self):
        self.write(".compass/README.md", "案件")
        self.write("design.md", "# 設計書\n\n旧版の仕様\n")
        code, result = self.release.command("export_excel.py", "design.md", "-o", "books/design.xlsx")
        self.assertEqual(code, 0, result)
        self.rows["基本設計"].append(["更新", "books/design.xlsx", "Excelの設計書を配布", "照合 [生成元](design.md)"])
        self.record_change()
        self.start()
        self.write("design.md", "# 設計書\n\n中間仕様\n")
        code, result = self.release.command("export_excel.py", "design.md", "-o", "books/design.xlsx")
        self.assertEqual(code, 0, result)
        self.write("design.md", "# 設計書\n\n最終仕様\n")
        self.assertIn("design.xlsx", self.finish(expected=1))

    def test_declaring_a_record_after_a_completed_ordinary_gate_requires_entry_in_status(self):
        self.start()
        self.finish()
        self.record_change()
        self.assertIn("公開可否 保留", self.gate("status"))
        self.assertIn("start", self.finish(expected=1))

    def test_declared_invalid_path_cannot_remove_the_post_release_marker(self):
        self.start("--change-record", "../other.md", expected=1)
        self.assertIn("変更", self.start(expected=1))
        name = "alternate.md"
        self.record_change(path=self.root / name)
        self.start("--change-record", name)
        self.assertIn("design.md", self.finish(expected=1))

    def test_standalone_original_excel_accepts_a_review_of_its_real_sheet_without_a_markdown_source(self):
        self.rows["基本設計"].clear()
        self.rows["リリース・生成物"] = [["追加", "books/cost.xlsx", "料金試算基準を納品", "単価台帳を確認 [原本照合](review.md)"]]
        self.record_change()
        self.start()
        book = self.root / "books/cost.xlsx"
        book.parent.mkdir()
        shutil.copyfile(test_release_publication.FRAMEWORK / "workflow/phase/investigation/references/cost-estimate.xlsx", book)
        version = hashlib.sha256(book.read_bytes()).hexdigest()
        for check in ("", "架空!A1 基準額を確認", "タイトル!A1"):
            self.write("review.md", version + "\n" + check)
            self.assertIn("cost.xlsx", self.finish(expected=1))
        self.write("review.md", version + "\nタイトル!A1 サービス別コスト試算表の表題を確認")
        self.finish()
        self.rows["リリース・生成物"][0][-1] = "内容を照合 [生成元](books/cost.xlsx) [照合記録](review.md)"
        self.record_change()
        self.assertIn("cost.xlsx", self.finish(expected=1))

    def test_design_and_an_unaffected_database_file_can_share_the_same_classification(self):
        self.rows["基本設計"].clear()
        self.rows["詳細設計・図・DB"] = [
            ["更新", "design.md", "API の重複応答を変更", "応答を照合 [記録](run.log)"],
            ["影響なし", "schema.sql", "既存キーを使い、列・制約・移行に変更がない", ""],
        ]
        self.write("schema.sql", "CREATE TABLE request (id INTEGER PRIMARY KEY)")
        self.record_change()
        self.start()
        self.write("design.md", "D-01 既存IDを返す")
        self.assertIn("公開可否 公開可", self.finish())

    def test_legacy_work_ids_with_unsafe_windows_filenames_can_choose_a_record(self):
        self.assertIn("着手可", self.start(work="ordinary."))
        for index, work in enumerate(("CON", "nul.billing", "COM1", "work.", "work ")):
            with self.subTest(work=work):
                self.assertIn("--change-record", self.start("--post-release", work=work, expected=1))
                name = f"change-{index}.md"
                self.record_change(path=self.root / name, work=f"`{work}`")
                self.assertIn("着手可", self.start("--change-record", name, work=work))

    def test_failed_start_input_preserves_a_valid_explicit_change_registration(self):
        self.record_change(path=self.root / "outside-default.md")
        self.start("--change-record", "outside-default.md", "--input-evidence", "missing.txt", expected=1)
        self.start()
        self.assertIn("design.md", self.finish(expected=1))

    def test_an_old_standard_workbook_is_reviewed_only_when_title_and_cover_match(self):
        self.write(".compass/README.md", "案件")
        self.write("design.md", "# 基本設計書\n\nB-01 現行設計\n")
        code, result = self.release.command("export_excel.py", "design.md", "-o", "books/基本設計書.xlsx")
        self.assertEqual(code, 0, result)
        path = self.root / "books/基本設計書.xlsx"
        with ZipFile(BytesIO(path.read_bytes())) as current, ZipFile(path, "w") as legacy:
            for item in current.infolist():
                body = current.read(item)
                if item.filename == "docProps/custom.xml":
                    body = b'<Properties xmlns="http://schemas.openxmlformats.org/officeDocument/2006/custom-properties"/>'
                legacy.writestr(item, body)
        self.record_change()
        self.assertIn("基本設計書.xlsx", self.start(expected=1))
        self.rows["リリース・生成物"] = [["影響なし", "books/基本設計書.xlsx", "旧版サポート専用の保存資料", ""]]
        self.record_change()
        self.start()
        self.write("design.md", "# 基本設計書\n\nB-01 新しい設計")
        self.finish()
