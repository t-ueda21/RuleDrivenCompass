"""Verify what a reader receives from the installed Markdown-to-Excel command."""

import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from xml.etree import ElementTree
from zipfile import ZipFile

from test_design_export_edges import PNG, SETUP


class ExcelFigureTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.env = {**os.environ, "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8", "PYTHONDONTWRITEBYTECODE": "1"}
        subprocess.run([sys.executable, str(SETUP), "--project", str(self.root)], cwd=self.root,
                       check=True, capture_output=True, env=self.env)
        self.scripts = self.root / ".compass/documents/scripts"
        self.exporter = self.scripts / "export_excel.py"
        self.docs = self.root / "documents"
        self.docs.mkdir()
        self.source = self.docs / "design.md"
        self.output = self.root / "books/読者用.xlsx"
        self.runner = self.root / "renderer-test.py"
        metadata = self.exporter.read_text(encoding="utf-8").split('"""', 1)[0]
        self.runner.write_text(metadata + """
import sys
from pathlib import Path
sys.path.insert(0, str(Path(".compass/documents/scripts").resolve()))
import export_excel, excel_figures
def render(source):
    with open("drawn.txt", "a", encoding="utf-8") as log:
        print(source.decode().splitlines()[0], file=log)
    return Path("known.png").read_bytes()
export_excel.render_mermaid = excel_figures.render_mermaid = render
export_excel.main()
""", encoding="utf-8")
        (self.root / "known.png").write_bytes(PNG)

    def export(self, markdown, *, stub=True, expected=0):
        self.source.write_text(markdown, encoding="utf-8")
        run = subprocess.run(["uv", "run", str(self.runner if stub else self.exporter),
                              str(self.source), "-o", self.output.name],
                             cwd=self.root, env=self.env, capture_output=True, encoding="utf-8", timeout=90)
        self.assertEqual(run.returncode, expected, run.stderr + run.stdout)
        return run.stderr + run.stdout

    def result(self, name):
        with ZipFile(self.output) as book:
            sheets = ElementTree.fromstring(book.read("xl/workbook.xml")).findall(".//{*}sheet")
            index = next(i for i, sheet in enumerate(sheets, 1) if sheet.get("name") == name)
            document = ElementTree.fromstring(book.read(f"xl/worksheets/sheet{index}.xml"))
            text = "\n".join(n.text or "" for n in document.findall(".//{*}t"))
            if document.find("{*}drawing") is None:
                return text, 0
            rel = ElementTree.fromstring(book.read(f"xl/worksheets/_rels/sheet{index}.xml.rels"))
            target = next(r.get("Target") for r in rel if r.get("Type").endswith("/drawing"))
            drawing = ElementTree.fromstring(book.read(target.lstrip("/")))
            return text, len(drawing.findall(".//{*}pic"))

    def test_fence_variants_including_blockquotes_render_without_code_and_preserve_other_languages(self):
        self.export("# 要件定義書\n\n## ユースケースと図（補足）\n\n### 受付の境界\n\n"
                    "~~~~Mermaid  title=取消判定\nflowchart TD\n  A --> B\n~~~~\n\n"
                    "> ~~~{.mermaid #receipt}\n> sequenceDiagram\n> A->>B: 取消受付\n> ~~~\n\n"
                    "~~text~~\n\n```python\nprint('example')\n```\n")
        text, count = self.result("ユースケース")
        self.assertEqual(count, 2)
        for literal in ("flowchart", "sequenceDiagram", "A --> B", "A->>B:"):
            self.assertNotIn(literal, text)
        self.assertIn("print('example')", text)

    def test_general_table_recognizes_mermaid_files_bare_paths_reference_links_and_image_pairs(self):
        for name, body in (("flow.mmd", "flowchart TD\n A --> B"), ("model.mermaid", "erDiagram\n A ||--o{ B : owns"),
                           ("call.mmd", "sequenceDiagram\n A->>B: cancel"), ("other.mmd", "flowchart LR\n C --> D")):
            (self.docs / name).write_text(body, encoding="utf-8")
        (self.docs / "flow.png").write_bytes(PNG)
        self.export("# 変更案\n\n## 図の比較\n\n| 目的 | 設計図 |\n|---|---|\n"
                    "| 判断 | ![判断結果](flow.png)・[編集元](flow.mmd) |\n"
                    "| 記録 | [関係図][model] |\n| 要求 | `call.mmd` |\n| 経路 | ![別の経路](other.mmd) |\n\n"
                    "[model]: model.mermaid\n")
        self.assertEqual(self.result("図の比較")[1], 4)
        self.assertCountEqual((self.root / "drawn.txt").read_text(encoding="utf-8").splitlines(),
                              ["erDiagram", "sequenceDiagram", "flowchart LR"])

    def test_paragraph_link_and_image_with_different_names_are_both_shown(self):
        (self.docs / "review.png").write_bytes(PNG)
        (self.docs / "different.mmd").write_text("flowchart TD\n A --> B", encoding="utf-8")
        self.export("# 変更案\n\n## 取消\n\n![既存の処理](review.png) と [新しい処理](different.mmd)\n")
        self.assertEqual(self.result("取消")[1], 2)

    def test_unlabelled_fences_html_pasted_table_and_plain_paragraph_show_figures(self):
        self.export("# 変更案\n\n## 取消期限\n\n~~~\nflowchart TD\n A --> B\n~~~\n\n"
                    "<pre class=\"mermaid\">\nsequenceDiagram\n A-&gt;&gt;B: 取消\n</pre>\n\n"
                    "| 資料 | 図 |\n|---|---|\n| 流れ | flowchart LR; C --> D |\n"
                    "| 関係 | \x60\x60\x60mermaid<br>erDiagram<br>BOOKING \\|\\|--o\\| CANCEL : records<br>\x60\x60\x60 |\n\n"
                    "照会の順序\nsequenceDiagram\n X->>Y: 確認\n\n"
                    "flowchart の記法については要件定義書を参照。\n\n~~~python\nvalue = 'flowchart TD'\n~~~\n")
        text, count = self.result("取消期限")
        self.assertEqual(count, 5)
        self.assertIn("照会の順序", text)
        self.assertIn("flowchart の記法", text)
        self.assertIn("value = 'flowchart TD'", text)
        for raw in ("A --> B", "sequenceDiagram", "erDiagram", "C --> D", "X->>Y"):
            self.assertNotIn(raw, text)

    def test_genuinely_missing_mermaid_cli_fails_and_reviewed_pair_works_without_it(self):
        self.env["RDC_MERMAID_CLI"] = str(self.root / "absent-mermaid-cli.js")
        self.export("# 変更案\n\n## 取消\n\n前版\n", stub=False)
        original = self.output.read_bytes()
        (self.docs / "rule.mmd").write_text("flowchart LR\n A --> B", encoding="utf-8")
        md = "# 変更案\n\n## 取消\n\n[期限の判定](rule.mmd)"
        self.export(md, stub=False, expected=2)
        self.assertEqual(self.output.read_bytes(), original)
        (self.docs / "rule.png").write_bytes(PNG)
        self.export(md + "・![確認済みの図](rule.png)\n", stub=False)
        self.assertEqual(self.result("取消")[1], 1)

    def test_customer_ledger_draws_only_a_diagram_in_the_explicitly_published_text(self):
        public = {"課題 ID": "Q-101", "共有範囲": "顧客共有", "状態": "確認待ち", "判断区分": "顧客判断",
                  "顧客向け確認事項": "取消時の順序\n~~~mermaid\nsequenceDiagram\nA->>B: 確認\n~~~",
                  "顧客向け回答期限": "", "判断根拠・参照先": "flowchart TD; A-->内部情報"}
        private = {**public, "課題 ID": "Q-102", "共有範囲": "内部限定", "顧客向け確認事項": "flowchart TD; 内部専用-->B"}
        runner = self.runner.read_text(encoding="utf-8").replace(
            "export_excel.main()", f"export_excel.read_ledger = lambda _: ({[public, private]!r}, [])\nexport_excel.main()")
        self.runner.write_text(runner, encoding="utf-8")
        run = subprocess.run(["uv", "run", str(self.runner), "--audience", "customer"], cwd=self.root, env=self.env,
                             capture_output=True, encoding="utf-8")
        self.assertEqual(run.returncode, 0, run.stderr)
        self.output = self.output.with_name("顧客確認事項一覧.xlsx")
        text, count = self.result("確認待ち")
        self.assertEqual(count, 1)
        for hidden in ("Q-102", "内部専用", "内部情報", "sequenceDiagram", "A->>B"):
            self.assertNotIn(hidden, text)
        self.assertEqual((self.root / "drawn.txt").read_text(encoding="utf-8").splitlines(), ["sequenceDiagram"])
        with ZipFile(self.output) as book:
            self.assertNotIn("docProps/custom.xml", book.namelist())
            self.assertFalse(book.comment)

    def test_single_figure_and_its_explanation_print_together_when_they_fit_a3(self):
        (self.docs / "policy.png").write_bytes(PNG)
        paragraphs = "\n\n".join(f"確認事項 {i}" for i in range(22))
        self.export(f"# 変更案\n\n## 取消期限\n\n{paragraphs}\n\n![期限の図](policy.png)\n\n期限と同時刻も受付。\n")
        with ZipFile(self.output) as book:
            sheet = ElementTree.fromstring(book.read("xl/worksheets/sheet3.xml"))
            self.assertEqual(sheet.find("{*}pageSetup").get("paperSize"), "8")
            self.assertEqual(sheet.find("{*}pageSetup").get("scale"), "100")
            self.assertEqual(sheet.findall(".//{*}rowBreaks/{*}brk"), [])

    def test_local_anchor_in_design_row_draws_once_in_its_owning_sheet(self):
        self.export("# 詳細設計書\n\n## 機能別の実装仕様（必須）\n\n"
                    "| 機能 ID・項目名 | シーケンス図 |\n|---|---|\n| F-02 | [取消順序](#取消順序) |\n\n"
                    "### 取消順序\n\n~~~mermaid\nsequenceDiagram\n A->>B: cancel\n~~~\n\n結果を通知する。\n")
        self.assertEqual(self.result("機能別シーケンス")[1], 1)

    def test_required_image_references_fail_without_changing_the_last_good_workbook(self):
        self.export("# 変更案\n\n## 目的\n\n前版\n")
        saved = self.output.read_bytes()
        for md in ("# 変更案\n\n## 取消\n\n| 項目 | 図 |\n|---|---|\n| 取消 | [判定](missing.mmd) |\n",
                   "# 基本設計書\n\n## 基本設計図の適用（必須）\n\n"
                   "| 図の種類 | 適用判断 | 図の参照先（該当時） |\n|---|---|---|\n| 業務・システムフロー図 | 必要 | |\n"):
            with self.subTest(markdown=md):
                self.export(md, expected=2)
                self.assertEqual(self.output.read_bytes(), saved)

    def test_generated_workbook_attests_sources_drawings_and_saved_contents(self):
        (self.docs / "approved.png").write_bytes(PNG)
        self.export("# 変更案\n\n## 取消\n\n![業務フロー](approved.png)\n")
        check = self.root / "verify.py"
        check.write_text("import json,sys\nfrom pathlib import Path\n"
                         f"sys.path.insert(0, {str(self.scripts)!r})\n"
                         "from excel_provenance import workbook_sources, matching_workbook_inputs\n"
                         "try:\n workbook = Path(sys.argv[1]); found = workbook_sources(Path.cwd(), workbook, Path(sys.argv[2]))\n"
                         " assert set(matching_workbook_inputs(workbook, found)) == set(found)\n print(json.dumps(found))\n"
                         "except ValueError as error:\n print(error)\n sys.exit(2)\n", encoding="utf-8")

        def verify(path, expected):
            run = subprocess.run([sys.executable, str(check), str(path), str(self.source)], cwd=self.root,
                                 env=self.env, capture_output=True, encoding="utf-8")
            self.assertEqual(run.returncode, expected, run.stdout + run.stderr)
            return run.stdout

        self.assertEqual(set(json.loads(verify(self.output, 0))), {"documents/design.md", "documents/approved.png"})
        with ZipFile(self.output) as book:
            custom = book.read("docProps/custom.xml").decode()
            self.assertTrue(all(len("".join(prop.itertext())) <= 255 for prop in ElementTree.fromstring(custom)))
            self.assertNotIn("approved.png", custom)
            self.assertNotIn("design.md", custom)
            altered = self.root / "edited.xlsx"
            with ZipFile(altered, "w") as edited:
                for member in book.infolist():
                    data = book.read(member)
                    if member.filename == "xl/worksheets/sheet3.xml":
                        data = data.replace(b"</worksheet>", b" </worksheet>")
                    edited.writestr(member, data)
                edited.comment = book.comment
        verify(altered, 2)
        (self.docs / "approved.png").write_bytes(PNG + b"updated")
        verify(self.output, 2)
