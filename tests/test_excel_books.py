"""Exercise the published Excel exporter from an initialized consumer project."""

import base64
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from xml.etree import ElementTree
from zipfile import ZipFile


ROOT = Path(__file__).resolve().parents[1]
SETUP = ROOT / "plugins/compass/skills/compass-setup/scripts/setup.py"
ISSUE_HEADERS = [
    "課題 ID", "発生フェーズ", "状態", "確認事項", "確認先", "確認日", "回答・決定日", "回答・決定内容",
    "判断根拠・参照先", "反映先", "反映確認・証跡", "影響する項目・範囲（補足）", "次の確認・対応予定（補足）",
]


def workbook_contents(path):
    with ZipFile(path) as workbook:
        sheets = ElementTree.fromstring(workbook.read("xl/workbook.xml")).findall(".//{*}sheet")
        text = " ".join(
            "".join(ElementTree.fromstring(workbook.read(name)).itertext())
            for name in workbook.namelist()
            if name.startswith("xl/worksheets/") and name.endswith(".xml")
        )
    return [sheet.get("name") for sheet in sheets], text


def worksheet_rows(book, index):
    with ZipFile(book) as package:
        sheet = ElementTree.fromstring(package.read(f"xl/worksheets/sheet{index}.xml"))
    return [["".join(cell.itertext()) for cell in row.findall("{*}c")]
            for row in sheet.findall(".//{*}sheetData/{*}row")]


def markdown_table(headers, rows):
    return "\n".join("| " + " | ".join(row) + " |" for row in [headers, ["---"] * len(headers), *rows])


class ExcelBooksTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "利用先 project"
        self.root.mkdir()
        self.env = {**os.environ, "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"}
        subprocess.run([sys.executable, str(SETUP), "--project", str(self.root)],
                       env=self.env, capture_output=True, check=True)
        self.exporter = self.root / ".compass/documents/scripts/export_excel.py"
        self.books = self.root / "books"
        self.docs = self.root / "deliverables"
        self.docs.mkdir()
        self.report = self.docs / "integration.md"
        self.report.write_text("# 結合試験書\n\nIT-01 実測値1234\n", encoding="utf-8")

    def export(self, *args, cwd=None, expected=0):
        result = subprocess.run(
            ["uv", "run", str(self.exporter), *map(str, args)], cwd=cwd or self.root,
            env=self.env, capture_output=True, encoding="utf-8", timeout=60,
        )
        self.assertEqual(result.returncode, expected, result.stdout + result.stderr)
        return result.stdout + result.stderr

    def issue(self, action, ticket, fields=None, *options):
        data = self.root.parent / "issue-fields.json"
        data.write_text(json.dumps(fields or {}, ensure_ascii=False), encoding="utf-8")
        cli = self.exporter.with_name("issue_log.py")
        command = [sys.executable, str(cli), action, "--project", str(self.root),
                   "--id", ticket, "--actor", "内部メモ用の担当者", "--fields", str(data), *options]
        run = subprocess.run(command, capture_output=True, encoding="utf-8", env=self.env)
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)

    def test_old_internal_issue_ledger_and_its_copy_export_only_the_current_form(self):
        private_headers = ["作業 ID", "判断区分", "決定責任者", "判定工程", "判定時点", "共有範囲",
                           "顧客向け確認事項", "顧客向け決定内容", "顧客向け回答期限", "顧客向け反映先", "確認版"]
        headers = [*ISSUE_HEADERS, *private_headers]
        event_headers = ["課題 ID", "記録日", "操作", "記録者", "操作理由", "操作 ID", "入力SHA-256", *headers[1:]]
        current = ["Q-015", "基本設計", "完了", r"選択 A\|B<br />次の行", "業務責任者",
                   "2026-11-22T16:02:58Z", "2026/11/24 08:30<!--rdc-date:2026-11-23T23:30:42Z-->",
                   "回答本文", "[会議録][record]", "R-201", "仕様書と照合", "対象範囲", "完了"]
        private = ["private-work", "開発判断", "private-owner", "basic-design", "着手前", "内部限定",
                   "private-question", "private-answer", "private-deadline", "private-reference",
                   "![private-evidence](evidence.png)"]
        event = ["Q-015", "2026-11-20", "決定", "private-actor", "private-history", "private-key", "f" * 64,
                 *current[1:], *private]
        log = self.root / ".compass/records/issue-log.md"
        copy = self.docs / "copied-record.markdown"
        for path, title in ((log, "課題管理表"), (copy, "予約受付 課題管理表")):
            path.write_text(
                f"# {title}\n\n## 文書管理\n\n| 記録項目 | 内容 |\n|---|---|\n| 対象 | 予約受付 |\n\n"
                "## 変更履歴\n\n| 版・日付 | 変更理由 |\n|---|---|\n| 2026-11-21 | 仕様レビュー |\n\n"
                "## 課題一覧\n\n" + markdown_table(headers, [[*current, *private]]) +
                "\n\n## 意思決定履歴\n\n" + markdown_table(event_headers, [event]) +
                "\n\n[record]: notes/meeting.md\n", encoding="utf-8")
            (path.parent / "evidence.png").write_bytes(base64.b64decode(
                "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="))
        self.export(log, copy)
        for title in ("課題管理表", "予約受付 課題管理表"):
            with self.subTest(title=title):
                book = self.books / f"{title}.xlsx"
                names, text = workbook_contents(book)
                self.assertEqual(names, ["タイトル", "変更履歴", "課題一覧"])
                self.assertIn("予約受付", text)
                self.assertIn("仕様レビュー", text)
                self.assertIn("2026/11/21", text)
                rows = worksheet_rows(book, 3)
                self.assertEqual(rows[1], ISSUE_HEADERS)
                self.assertEqual(rows[2], [*current[:3], "選択 A|B\n次の行", "業務責任者",
                                           "2026/11/23 01:02", "2026/11/24 08:30", "回答本文",
                                           "会議録 (notes/meeting.md)", *current[9:]])
                with ZipFile(book) as package:
                    self.assertFalse(any(p.startswith("xl/media/") for p in package.namelist()))
                    xml = " ".join(ElementTree.tostring(ElementTree.fromstring(package.read(p)), encoding="unicode")
                                   for p in package.namelist() if p.endswith((".xml", ".rels")))
                for marker in (*private_headers, "private-", "f" * 64, "rdc-date:", "意思決定履歴"):
                    self.assertNotIn(marker, xml)

    def test_empty_project_ledger_uses_the_standard_form_and_other_reports_keep_their_sections(self):
        log = self.root / ".compass/records/issue-log.md"
        unrelated = self.docs / "review.md"
        tables = ("## 課題一覧\n\n" + markdown_table([*ISSUE_HEADERS, "作業 ID"], []) +
                  "\n\n## 意思決定履歴\n\n" + markdown_table(["課題 ID", "状態", "操作", "操作理由"], []) + "\n")
        log.write_text("# 予約台帳\n\n" + tables, encoding="utf-8")
        unrelated.write_text("# レビュー議事録\n\n" + tables, encoding="utf-8")
        self.export(log, unrelated)
        book = self.books / "予約台帳.xlsx"
        self.assertEqual(workbook_contents(book)[0], ["タイトル", "変更履歴", "課題一覧"])
        self.assertEqual(worksheet_rows(book, 3)[1:], [ISSUE_HEADERS, [""] * 13])
        with ZipFile(book) as package:
            sheet = ElementTree.fromstring(package.read("xl/worksheets/sheet3.xml"))
        self.assertEqual(sheet.find("{*}autoFilter").get("ref"), "A3:M4")
        self.assertEqual(sheet.find(".//{*}pane").get("topLeftCell"), "D4")
        names, text = workbook_contents(self.books / "レビュー議事録.xlsx")
        self.assertIn("意思決定履歴", names)
        self.assertIn("操作理由", text)

    def test_headerless_legacy_issue_columns_and_project_notes_survive_on_the_issue_sheet(self):
        log = self.docs / "early.md"
        log.write_text(
            markdown_table(["ID", "フェーズ", "確認事項", "回答・決定", "反映先", "状態", "案件メモ"],
                           [["Q-090", "調査", "受付条件", "合意", "R-90", "完了", "独自の記録"]]) +
            "\n\n## 連絡先\n\nレビュー担当は業務課。\n", encoding="utf-8")
        self.export(log, "-o", "旧台帳.xlsx")
        book = self.books / "旧台帳.xlsx"
        names, text = workbook_contents(book)
        self.assertEqual(names, ["タイトル", "変更履歴", "課題一覧"])
        rows = worksheet_rows(book, 3)
        self.assertIn(ISSUE_HEADERS, rows)
        self.assertIn(["Q-090", "調査", "完了", "受付条件", "", "", "", "合意", "", "R-90", "", "", ""], rows)
        for note in ("案件メモ", "独自の記録", "連絡先", "レビュー担当は業務課。"):
            self.assertIn(note, text)
        self.assertLessEqual(max(map(len, rows)), 13)

    def test_ledger_commands_export_current_text_with_escaped_markdown_delimiters(self):
        log = self.root / ".compass/records/issue-log.md"
        question = "記号 \\| と <br /> の例。\n共有先 " + r"\\server\資料" + "\\"
        self.issue("register", "Q-036", {"作業 ID": "private-work", "発生フェーズ": "調査", "判断区分": "開発判断",
                   "決定責任者": "private-owner", "判定工程": "basic-design", "判定時点": "完了前", "確認事項": question})
        self.export(log)
        book = self.books / "課題管理表.xlsx"
        names, text = workbook_contents(book)
        self.assertEqual(names, ["タイトル", "変更履歴", "課題一覧"])
        self.assertIn(ISSUE_HEADERS, worksheet_rows(book, 3))
        data = next(row for row in worksheet_rows(book, 3) if row[0] == "Q-036")
        self.assertEqual(data[3], question)
        self.assertNotIn("private-", text)
        copy = self.docs / "copied-issue-log.md"
        copy.write_bytes(log.read_bytes())
        self.export(copy, "-o", "台帳コピー.xlsx")
        copied = self.books / "台帳コピー.xlsx"
        self.assertEqual(workbook_contents(copied), (names, text))
        self.assertEqual(worksheet_rows(copied, 3), worksheet_rows(book, 3))
        self.assertNotIn("rdc-issue-log:", text)

    def test_customer_projection_of_legacy_rows_is_private_by_default(self):
        log = self.root / ".compass/records/issue-log.md"
        log.write_text(
            "# 課題管理表\n\n> 社内限定の表紙\n\n## 変更履歴\n\n社内限定の履歴\n\n"
            "## 課題一覧\n\n| 課題 ID | 発生フェーズ | 確認事項 | 回答・決定内容 | 反映先 | 状態 |\n"
            "|---|---|---|---|---|---|\n| Q-090 | 調査 | 社内限定の質問 | 社内限定の回答 | D-00 | 完了 |\n"
            "\n## 自由記述\n\n社内限定の別章\n", encoding="utf-8")
        self.export("--audience", "customer", log)
        output = self.books / "顧客確認事項一覧.xlsx"
        names, text = workbook_contents(output)
        self.assertEqual(names, ["タイトル", "変更履歴", "確認待ち", "決定履歴"])
        self.assertNotIn("Q-090", text)
        self.assertNotIn("社内限定", text)
        self.export(log)
        self.assertIn("社内限定の回答", workbook_contents(self.books / "課題管理表.xlsx")[1])

    def test_customer_export_follows_decision_and_reflection_without_disclosing_internal_cells(self):
        log = self.root / ".compass/records/issue-log.md"
        fields = {"作業 ID": "cancel", "発生フェーズ": "調査", "判断区分": "顧客判断",
                  "決定責任者": "予約業務責任者", "判定工程": "requirements-definition",
                  "判定時点": "完了前", "共有範囲": "顧客共有", "確認事項": "社内限定の質問原文",
                  "顧客向け確認事項": "取消期限を24時間前または開始直前から選択してください。",
                  "顧客向け回答期限": "要件定義レビューまで"}
        self.issue("register", "Q-021", fields)
        self.issue("ask", "Q-021", {"確認先": "予約業務責任者"}, "--reason", "予約レビューの期限に関する質問")
        self.issue("register", "Q-022", {**fields, "作業 ID": "storage", "共有範囲": "内部限定",
                                        "判断区分": "開発判断", "決定責任者": "開発側",
                                        "顧客向け確認事項": "", "顧客向け回答期限": ""})
        book = self.books / "顧客確認事項一覧.xlsx"
        self.export("--audience", "customer", log)
        names, text = workbook_contents(book)
        self.assertIn(fields["顧客向け確認事項"], text)
        self.assertNotIn("Q-022", text)
        self.issue("defer", "Q-021", {"確認先": "予約業務責任者", "判断根拠・参照先": "内部メモ用の会議記録",
                                     "次の確認・対応予定（補足）": "翌営業日に確認"}, "--reason", "準備時間を調査中")
        self.export("--audience", "customer", log)
        _, on_hold = workbook_contents(book)
        self.assertEqual(on_hold.count("確認依頼"), 1)
        self.assertIn(fields["顧客向け確認事項"], on_hold)
        self.issue("decide", "Q-021", {"確認先": "予約業務責任者", "回答・決定内容": "受取開始の24時間前まで。期限ちょうどを含む。",
                                      "判断根拠・参照先": "社内限定の根拠",
                                      "顧客向け決定内容": "受取開始の24時間前まで。期限ちょうどを含む。"},
                   "--answer-quote", "社内限定の原文。期限は受取の24時間前まで。")
        self.export("--audience", "customer", log)
        def sheet(label):
            with ZipFile(book) as archive:
                data = archive.read(f"xl/worksheets/sheet{names.index(label)+1}.xml")
            return "".join(ElementTree.fromstring(data).itertext())
        self.assertNotIn("Q-021", sheet("確認待ち"))
        self.assertIn("期限ちょうどを含む", sheet("決定履歴"))
        spec = self.docs / "取消仕様.md"
        spec.write_text("## R-12 予約取消\n受取開始の24時間前まで。\n\n## AC-12 取消期限\n期限ちょうどを含む。\n", encoding="utf-8")
        self.issue("reflect", "Q-021", {"反映先": "R-12 ← 受取開始の24時間前まで\nAC-12 ← 期限ちょうどを含む",
                                       "反映確認・証跡": "社内限定の照合", "顧客向け反映先": "R-12"}, "--evidence", str(spec))
        self.export("--audience", "customer", log)
        self.assertEqual(sheet("決定履歴").count("Q-021"), 1)
        self.assertIn("R-12", sheet("決定履歴"))
        with ZipFile(book) as archive:
            xml = "".join("".join(ElementTree.fromstring(archive.read(path)).itertext())
                          for path in archive.namelist() if path.endswith((".xml", ".rels")))
        for private in ("社内限定", "内部メモ用の担当者", "Q-022", "AC-12", ".compass/records"):
            self.assertNotIn(private, xml)
        self.issue("update", "Q-021", {"顧客向け決定内容": "予約開始の24時間前を含む。"},
                   "--reason", "顧客向けの表記を訂正")
        self.export("--audience", "customer", log)
        self.assertIn("予約開始の24時間前を含む。", sheet("決定履歴"))
        self.assertNotIn("期限ちょうどを含む", sheet("決定履歴"))
        self.issue("update", "Q-021", {"共有範囲": "内部限定"}, "--reason", "顧客向け共有を解除")
        self.export("--audience", "customer", log)
        self.assertNotIn("Q-021", workbook_contents(book)[1])
        self.issue("update", "Q-021", {"共有範囲": "顧客共有", "顧客向け決定内容": "再承認した通知文"},
                   "--reason", "今回確認した通知文だけを再公開")
        self.export("--audience", "customer", log)
        public_text = workbook_contents(book)[1]
        self.assertIn("再承認した通知文", public_text)
        self.assertNotIn("24時間前", public_text)
        self.assertNotIn("R-12", public_text)

    def test_internal_owner_can_publish_an_approved_customer_notice(self):
        log = self.root / ".compass/records/issue-log.md"
        self.issue("register", "Q-055", {"作業 ID": "maintenance", "発生フェーズ": "調査", "判断区分": "開発判断",
                   "決定責任者": "開発責任者", "判定工程": "basic-design", "判定時点": "完了前",
                   "確認事項": "社内限定の更新方式", "共有範囲": "顧客共有"})
        self.issue("decide", "Q-055", {"回答・決定内容": "社内限定の機器交換",
                                      "判断根拠・参照先": "社内限定の保守計画", "顧客向け決定内容": "早朝に15分間停止"})
        self.export("--audience", "customer", log)
        _, text = workbook_contents(self.books / "顧客確認事項一覧.xlsx")
        self.assertIn("早朝に15分間停止", text)
        self.assertNotIn("社内限定", text)
        self.assertNotIn("確認依頼", text)

    def test_customer_mode_rejects_unrelated_documents_and_templates(self):
        self.export("--audience", "customer", self.report, expected=2)
        self.export("--audience", "customer", "--templates", expected=2)
        self.export(self.report, "-o", "顧客確認事項一覧.xlsx", expected=2)
        self.assertFalse(self.books.exists())

    def test_explicit_publication_of_a_legacy_decision_preserves_its_original_date(self):
        log = self.root / ".compass/records/issue-log.md"
        log.write_text(
            "# 課題管理表\n\n## 課題一覧\n\n"
            "| 課題 ID | 発生フェーズ | 状態 | 確認事項 | 確認先 | 確認日 | 回答・決定日 | 回答・決定内容 | "
            "判断根拠・参照先 | 反映先 | 反映確認・証跡 | 影響する項目・範囲（補足） | 次の確認・対応予定（補足） |\n"
            + "|" + "---|" * 13 + "\n"
            "| Q-090 | 基本設計 | 完了 | 保守時間 | 社内会議 | 2026-10-01 | 2026-10-02 | 社内限定の記録 | "
            "会議録 | D-10 | 設計レビュー | 運用 | 完了 |\n", encoding="utf-8")
        self.issue("update", "Q-090", {"共有範囲": "顧客共有", "顧客向け決定内容": "保守は午前8時まで。",
                                      "顧客向け反映先": "運用案内"}, "--reason", "通知文を確認")
        self.export("--audience", "customer", log)
        text = workbook_contents(self.books / "顧客確認事項一覧.xlsx")[1]
        self.assertIn("2026/10/02", text)
        self.assertIn("保守は午前8時まで。", text)
        self.assertNotIn("社内限定", text)

    def test_customer_export_serializes_snapshot_and_publication_with_ledger_writers(self):
        # An older export must not replace a newer workbook after permission was revoked.
        inspection = """
import sqlite3, sys
from contextlib import closing
from pathlib import Path
sys.path.insert(0, str(Path(sys.argv[1]).parent))
import export_excel
log = Path('.compass/records/issue-log.md').resolve()
observed = []
def locked_at(name, operation):
    def checked(*args):
        with closing(sqlite3.connect(log.with_suffix('.lock'), timeout=0)) as outsider:
            try:
                outsider.execute('BEGIN IMMEDIATE')
            except sqlite3.OperationalError as error:
                assert 'locked' in str(error).lower(), error
            else:
                raise AssertionError('ledger writer could interleave at ' + name)
        observed.append(name)
        return operation(*args)
    return checked
export_excel.read_ledger = locked_at('read', export_excel.read_ledger)
export_excel.save_workbook = locked_at('publish', export_excel.save_workbook)
sys.argv = ['export_excel.py', '--audience', 'customer', str(log)]
export_excel.main()
assert observed == ['read', 'publish'], observed
"""
        run = subprocess.run(["uv", "run", "--with", "markdown-it-py==4.0.0", "--with", "openpyxl==3.1.5",
                              "python", "-B", "-c", inspection, str(self.exporter)],
                             cwd=self.root, env=self.env, capture_output=True, encoding="utf-8", timeout=60)
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)

    def test_first_export_creates_books_and_reexport_updates_the_same_workbook(self):
        self.assertFalse(self.books.exists())
        self.export(self.report)
        output = self.books / "結合試験書.xlsx"
        sheets, text = workbook_contents(output)
        self.assertEqual(sheets[:2], ["タイトル", "変更履歴"])
        self.assertIn("実測値1234", text)
        self.report.write_text("# 結合試験書\n\n再試験の実測値5678\n", encoding="utf-8")
        self.export(self.report)
        self.assertIn("実測値5678", workbook_contents(output)[1])
        self.assertEqual(list(self.books.iterdir()), [output])

    def test_subdirectory_invocation_uses_project_books(self):
        self.export(self.report.name, cwd=self.docs)
        self.assertTrue((self.books / "結合試験書.xlsx").is_file())
        self.assertFalse((self.docs / "books").exists())

    def test_screen_feedback_stays_in_the_requirements_workbook(self):
        document = self.docs / "requirements.md"
        feedback = (
            "## 画面試作とフィードバック（補足）\n\n"
            "| 画面 | 課題 ID | 要件 | 判定条件 |\n|---|---|---|---|\n"
            "| 予約 v2 | Q-017 | REQ-12 | AC-04 |\n"
        )
        for title in ("要件定義書", "備品受取予約　要件定義書"):
            with self.subTest(title=title):
                document.write_text(f"# {title}\n\n{feedback}", encoding="utf-8")
                self.export(document)
                book = self.books / f"{title}.xlsx"
                sheets, _ = workbook_contents(book)
                self.assertEqual(sheets[:2], ["タイトル", "変更履歴"])
                self.assertIn("画面レビュー", sheets)
                with ZipFile(book) as workbook:
                    page = workbook.read(f"xl/worksheets/sheet{sheets.index('画面レビュー') + 1}.xml")
                    text = "".join(ElementTree.fromstring(page).itertext())
                for value in ("予約 v2", "Q-017", "REQ-12", "AC-04"):
                    self.assertIn(value, text)

    def test_installed_exporter_from_outside_uses_its_own_project_books(self):
        self.export(self.report, cwd=self.root.parent)
        self.assertTrue((self.books / "結合試験書.xlsx").is_file())
        self.assertFalse((self.root.parent / "books").exists())

    def test_compatible_output_options_keep_named_files_in_books(self):
        self.export(self.report, "-o", "books")
        self.export("-o", self.books / "納品用.xlsx", self.report)
        self.export(self.report.name, "--output", "確認用.xlsx", cwd=self.docs)
        self.assertEqual({p.name for p in self.books.iterdir()},
                         {"結合試験書.xlsx", "納品用.xlsx", "確認用.xlsx"})
        self.assertFalse((self.docs / "確認用.xlsx").exists())

    def test_other_output_directories_are_rejected_before_writing(self):
        for output in ("filled", "別フォルダ/試験.xlsx", "books/../escaped.xlsx",
                       self.root.parent / "outside.xlsx", "books/nested/test.xlsx"):
            with self.subTest(output=output):
                self.assertIn("books", self.export(self.report, "-o", output, expected=2))
        self.assertFalse(self.books.exists())
        self.assertFalse((self.root / "filled").exists())
        self.assertFalse((self.root / "別フォルダ").exists())
        self.assertFalse((self.root / "escaped.xlsx").exists())
        self.assertFalse((self.root.parent / "outside.xlsx").exists())

    def test_redirected_books_cannot_write_into_another_directory(self):
        elsewhere = self.root.parent / "elsewhere"
        elsewhere.mkdir()
        if os.name == "nt":
            subprocess.run(
                ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command",
                 "$ErrorActionPreference='Stop'; New-Item -ItemType Junction "
                 "-Path $env:RDC_TEST_LINK -Target $env:RDC_TEST_TARGET | Out-Null"],
                env={**self.env, "RDC_TEST_LINK": str(self.books), "RDC_TEST_TARGET": str(elsewhere)},
                capture_output=True, check=True,
            )
        else:
            self.books.symlink_to(elsewhere, target_is_directory=True)
        self.assertIn("books", self.export(self.report, "-o", "books", expected=2))
        self.assertEqual(list(elsewhere.iterdir()), [])

    def test_templates_and_filled_reports_cannot_overwrite_each_other(self):
        self.export("--templates", self.report)
        output = self.books / "結合試験書.xlsx"
        template = self.books / "テンプレート_結合試験書.xlsx"
        self.assertIn("実測値1234", workbook_contents(output)[1])
        self.assertNotIn("実測値1234", workbook_contents(template)[1])

        issue_template = self.books / "テンプレート_課題管理表.xlsx"
        self.assertEqual(workbook_contents(issue_template)[0], ["タイトル", "変更履歴", "課題一覧"])
        self.assertEqual(worksheet_rows(issue_template, 3)[1:], [ISSUE_HEADERS, [""] * 13])
        for phase in ("単体試験", "結合試験", "総合試験"):
            name = f"テンプレート_{phase}不具合管理表.xlsx"
            sheets, body = workbook_contents(self.books / name)
            self.assertEqual(sheets, ["タイトル", "変更履歴", "不具合一覧", "観測・再試験", "処置履歴"])
            self.assertIn(phase + "不具合管理表", body)
            self.assertNotIn("（UTC）", body)
        self.assertEqual(len(list(self.books.glob("テンプレート_*.xlsx"))), 13)
        self.assertEqual(len(list(self.books.iterdir())), 14)
        original = output.read_bytes()
        self.export("--templates", "-o", "books")
        source = self.root / ".compass/workflow/phase/integration-testing/references/template.md"
        self.export(source)
        self.assertEqual(original, output.read_bytes())
        self.export(source, "-o", "個別.xlsx")
        self.assertTrue((self.books / "テンプレート_個別.xlsx").is_file())
        self.assertFalse((self.books / "個別.xlsx").exists())
        self.export(self.report, "-o", template, expected=2)
        self.assertNotIn("実測値1234", workbook_contents(template)[1])

    def test_investigation_and_requirements_templates_use_the_agreed_workbooks(self):
        for phase, document, names, legend in (
            ("investigation", "調査報告書", ["タイトル", "変更履歴", "調査一覧"], "E＝試験・試算の調査記録"),
            ("requirements-definition", "要件定義書",
             ["タイトル", "変更履歴", "概要", "全体構成", "機能要件", "非機能要件", "受入条件"],
             "凡例: FR＝機能要件、REQ＝要求元、AC＝受け入れ条件"),
        ):
            with self.subTest(phase=phase):
                source = self.root / f".compass/workflow/phase/{phase}/references/template.md"
                self.export(source)
                book = self.books / f"テンプレート_{document}.xlsx"
                sheets, text = workbook_contents(book)
                self.assertEqual(sheets, names)
                self.assertIn(legend, text)
                if phase == "investigation":
                    self.assertIn("Q＝課題管理表", text)
                else:
                    self.assertIn(["機能", "役割", "他の機能との関係", "備考"], worksheet_rows(book, 4))
                    self.assertIn(["要件ID", "機能", "要件", "要件内容", "根拠・関連ID", "受入条件", "備考"],
                                  worksheet_rows(book, 5))
                    self.assertIn(["要件ID", "観点", "要件", "要件内容", "根拠・関連ID", "受入条件", "備考"],
                                  worksheet_rows(book, 6))
                    self.assertIn(["受入条件ID", "項目名", "前提", "手順", "合格基準", "対応ID", "備考"],
                                  worksheet_rows(book, 7))
                    with ZipFile(book) as package:
                        title_xml = package.read("xl/worksheets/sheet1.xml")
                        self.assertIn(b'<row r="12" ht="27"', title_xml)
                        self.assertIn(b'r="A13"', title_xml)
                        styles = ElementTree.fromstring(package.read("xl/styles.xml"))
                        borders = styles.find("{*}borders")
                        self.assertEqual(len(borders[0]), 0)
                        formats = styles.find("{*}cellXfs")
                        functional = ElementTree.fromstring(package.read("xl/worksheets/sheet5.xml"))
                        self.assertEqual(functional.find(".//{*}sheetView").get("showGridLines"), "0")
                        for address, expected in (("A1", None), ("A4", "thin"), ("A5", "thin")):
                            cell = functional.find(f".//{{*}}c[@r='{address}']")
                            border_id = int(formats[int(cell.get("s", "0"))].get("borderId"))
                            border = borders[border_id]
                            for side in ("left", "right", "top", "bottom"):
                                edge = border.find(f"{{*}}{side}")
                                self.assertEqual(edge.get("style") if edge is not None else None, expected)
                        for index in (4, 5, 6, 7):
                            table = package.read(f"xl/worksheets/sheet{index}.xml")
                            self.assertIn(b'<autoFilter ref="A4:', table)
                        xml = package.read("xl/worksheets/sheet6.xml").decode("utf-8")
                        self.assertIn('sqref="B5:B1048576"', xml)
                        self.assertIn("可用性,性能・拡張性,運用・保守性,移行性,セキュリティ,システム環境・エコロジー", xml)
                        self.assertNotIn(b"<dataValidation", package.read("xl/worksheets/sheet5.xml"))
                self.assertIn(["版", "日付", "担当", "変更箇所", "変更内容"], worksheet_rows(book, 2))
                with ZipFile(book) as package:
                    styles = package.read("xl/styles.xml")
                    self.assertIn(b"0072BC", styles)
                    self.assertIn(b'Meiryo UI', styles)
                    for index in range(1, len(sheets) + 1):
                        xml = package.read(f"xl/worksheets/sheet{index}.xml")
                        self.assertNotIn(b"<mergeCell", xml)
                        self.assertNotIn(b"<hyperlink", xml)

    def test_new_requirements_format_exports_proof_of_concept_success_criteria(self):
        template = self.root / ".compass/workflow/phase/requirements-definition/references/template.md"
        source = self.root / "試作要件.md"
        text = template.read_text(encoding="utf-8")
        marker = "## 仮説と成功条件（試作必須）"
        before, success = text.split(marker, 1)
        success = success.replace(
            "|  |  |  |  |  |  |",
            "| SC-01 予約照会 | FR-01 | 利用者が予約状態を確認できる | 模擬予約 | 予約を照会する | 予約の状態が表示される |",
            1,
        )
        source.write_text(before + marker + success, encoding="utf-8")
        self.export(source, "-o", "試作要件.xlsx")
        sheets, contents = workbook_contents(self.books / "試作要件.xlsx")
        self.assertEqual(sheets, ["タイトル", "変更履歴", "概要", "全体構成", "機能要件", "非機能要件", "成功条件"])
        self.assertIn("SC-01 予約照会", contents)

    def test_previous_acceptance_columns_export_in_the_current_order(self):
        template = self.root / ".compass/workflow/phase/requirements-definition/references/template.md"
        source = self.root / "以前の受入条件.md"
        text = template.read_text(encoding="utf-8").replace("# 要件定義書", "# 備品予約アプリ 要件定義書", 1)
        marker = "## 受け入れ条件（本番必須）"
        before, after = text.split(marker, 1)
        after = after.replace(
            "| 受入条件ID | 項目名 | 前提 | 手順 | 合格基準 | 対応ID | 備考 |",
            "| 受入条件ID | 項目名 | 対応要件ID | 前提 | 手順 | 合格基準 | 備考 |",
            1,
        ).replace(
            "|  |  |  |  |  |  |  |",
            "| AC-01 | 予約照会 | FR-01 | 予約済み | 予約を選択 | 状態が表示される | － |",
            1,
        )
        source.write_text(before + marker + after, encoding="utf-8")
        self.export(source, "-o", "以前の受入条件.xlsx")
        book = self.books / "以前の受入条件.xlsx"
        self.assertIn(
            ["AC-01", "予約照会", "予約済み", "予約を選択", "状態が表示される", "FR-01", "－"],
            worksheet_rows(book, 7),
        )
        with ZipFile(book) as package:
            title = package.read("xl/worksheets/sheet1.xml")
            self.assertIn(b'r="A12"', title)
            self.assertIn("備品予約アプリ".encode(), title)

    def test_defect_export_creates_three_independent_books_even_without_observations(self):
        self.export("--defects")
        names = {phase + "不具合管理表.xlsx" for phase in ("単体試験", "結合試験", "総合試験")}
        self.assertEqual({p.name for p in self.books.iterdir()}, names)
        self.export(".compass/records/defect-log.md")
        self.assertEqual({p.name for p in self.books.iterdir()}, names)
        self.export("--defects", "--audience", "customer", expected=2)
        self.export("--defects", "-o", "全体.xlsx", expected=2)
        self.assertEqual({p.name for p in self.books.iterdir()}, names)
        direct = self.root / ".compass/documents/templates/unit-testing-defect-log.md"
        self.export(direct)
        self.assertTrue((self.books / "テンプレート_単体試験不具合管理表.xlsx").is_file())

    def test_customer_deadline_with_offset_and_prose_uses_the_same_japanese_time(self):
        log = self.root / ".compass/records/issue-log.md"
        self.issue("register", "Q-017", {"作業 ID": "deadline", "発生フェーズ": "調査", "判断区分": "顧客判断",
                   "決定責任者": "予約業務責任者", "判定工程": "requirements-definition", "判定時点": "完了前",
                   "共有範囲": "顧客共有", "確認事項": "予約締切の決定",
                   "顧客向け確認事項": "予約締切を選択してください。", "顧客向け回答期限": "2026-11-22T16:02:58.999Zまでに"})
        self.issue("ask", "Q-017", {"確認先": "予約業務責任者"}, "--reason", "予約レビューの期限に関する質問")
        self.export("--audience", "customer", log)
        _, content = workbook_contents(self.books / "顧客確認事項一覧.xlsx")
        self.assertIn("2026/11/23 01:02までに", content)
        self.assertNotIn("16:02:58.999", content)
        self.assertNotIn("rdc-date", content)

    def test_non_test_books_format_date_fields_only_and_respect_original_precision(self):
        report = self.docs / "release.md"
        report.write_text(
            "# リリース書\n\n## 文書管理\n\n| 記録項目 | 内容 |\n|---|---|\n"
            "| 文書版または更新日 | v3 / 2026-11-22 |\n\n## 変更履歴\n\n"
            "| 版・日付 | 変更内容 |\n|---|---|\n| v3 / 2026-11-22 | 更新 |\n\n"
            "## 配布・配備の実績\n\n| 実施日時・結果 | 操作例 | 記録日時（UTC） |\n|---|---|---|\n"
            "| 2026-11-21T15:04:58.123456Z 配備成功 | 入力値 2026-11-21T15:04:58.123456Z | 2026-11-21 15:08:59 |\n",
            encoding="utf-8")
        self.export(report)
        text = workbook_contents(self.books / "リリース書.xlsx")[1]
        for expected in ("v3 / 2026/11/22", "2026/11/22 00:04 配備成功",
                         "入力値 2026-11-21T15:04:58.123456Z", "2026/11/22 00:08"):
            self.assertIn(expected, text)
        self.assertNotIn("（UTC）", text)
        self.assertNotIn("2026/11/22 00:00", text)

    def test_batch_collisions_and_invalid_batch(self):
        second = self.docs / "other.md"
        second.write_text("# 結合試験書\n\n別のケース\n", encoding="utf-8")
        self.export(self.report, second, "-o", "books/単一.xlsx", expected=2)
        self.export(self.report, "missing.md", "-o", "books", expected=2)
        self.assertFalse(self.books.exists())
        self.export(self.report, second, "-o", self.books)
        self.assertIn("実測値1234", workbook_contents(self.books / "結合試験書.xlsx")[1])
        self.assertIn("別のケース", workbook_contents(self.books / "結合試験書 (2).xlsx")[1])


if __name__ == "__main__":
    unittest.main()
