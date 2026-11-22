"""Check design figure placement and single-workbook annex exports through the installed CLI."""

import base64
import os
import re
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from shutil import copytree
from xml.etree import ElementTree
from zipfile import ZipFile
import zlib


ROOT = Path(__file__).resolve().parents[1]
SETUP = ROOT / "plugins/compass/skills/compass-setup/scripts/setup.py"
FIXTURES = ROOT / "tests/fixtures/decision_workflow"
PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAALQAAABGCAAAAABA/OH8AAABUklEQVR42u3YvWoCQRQF4DOyYNhGIZAXEBK0UGyEFCEi"
    "BFIlr6CQOs9iK1j5BqKFsUiXKk2SJm0s7dIkEAkcC5cF0WJ23B8WzzRb7b0fl7t3ZscQ+VsFCC200EILLbTQQgsttNB"
    "CC53A8gAAJvqLsfxbOubNcaUjF87Eld8prz5EoYUW+njRw+IyE4bfvm5O7Kc1NzM7GPL357We3ZA/YBs33AlT/sb73cI27"
    "3alf38epinU1ezbUOueY3s83V58rZAKe8f93Hdsj+7byWJ0k3h7hOeOMIzf+nvtzK3zkiSDx/8lOXukxYqt5EG8EvlRss"
    "pLklvt8dIAruYZzbHTSuSjKQBg3AH8s89qwj8BJgwQNvaqXcDAdeTZ5z0MTccwmxe8LDqBOdzGqbOH0EILLTSO4AIyxnsu"
    "pHC/lstKG6qnhRZaaKGFFlpooYUWWmihE1hrzNGaAoifIbwAAAAASUVORK5CYII="
)


class DesignExportEdges(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.env = {**os.environ, "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8", "PYTHONDONTWRITEBYTECODE": "1"}
        subprocess.run([sys.executable, str(SETUP), "--project", str(self.root)], check=True,
                       capture_output=True, env=self.env)
        self.exporter = self.root / ".compass/documents/scripts/export_excel.py"
        self.docs = self.root / "docs"
        copytree(FIXTURES, self.docs)
        self.detail = self.docs / "detailed-design.md"
        self.annex = self.docs / "database-design.md"
        self.basic = self.docs / "basic-design.md"
        for figure in (self.docs / "figures").glob("*.mmd"):
            figure.with_suffix(".png").write_bytes(PNG)
        for document in (self.basic, self.detail, self.annex):
            self.replace(document, ".mmd", ".png")
        self.books = self.root / "books"

    def replace(self, path, before, after):
        source = path.read_text(encoding="utf-8")
        self.assertIn(before, source)
        path.write_text(source.replace(before, after), encoding="utf-8")

    def export(self, *paths, expected=0, entry=None):
        result = subprocess.run(["uv", "run", str(entry or self.exporter), *map(str, paths)], cwd=self.root,
                                capture_output=True, env=self.env, timeout=60, encoding="utf-8")
        self.assertEqual(result.returncode, expected, result.stdout + result.stderr)
        return result.stdout + result.stderr

    def worksheet(self, archive, name):
        sheets = ElementTree.fromstring(archive.read("xl/workbook.xml")).findall(".//{*}sheet")
        names = [sheet.get("name") for sheet in sheets]
        self.assertIn(name, names)
        return ElementTree.fromstring(archive.read(f"xl/worksheets/sheet{names.index(name) + 1}.xml"))

    def test_formatted_required_decision_includes_annex_model_and_tables(self):
        self.replace(self.detail, "| 必要 |", "| **必要** |")
        self.export(self.detail)
        with ZipFile(self.books / "詳細設計書.xlsx") as book:
            self.assertIsNotNone(self.worksheet(book, "DBモデル").find(".//{*}drawing"))
            self.assertIn("equipment_id", "".join(self.worksheet(book, "テーブル定義").itertext()))

    def test_passing_annex_and_owner_yields_only_the_owner_workbook(self):
        self.export(self.annex, self.detail)
        self.assertEqual([path.name for path in self.books.glob("*.xlsx")], ["詳細設計書.xlsx"])

    def test_unowned_annex_requires_the_detailed_design(self):
        output = self.export(self.annex, expected=2)
        self.assertIn("詳細設計書", output)
        self.assertEqual(list(self.books.glob("*.xlsx")), [])

    def test_unrelated_links_stay_text_and_explicit_local_image_is_embedded(self):
        report = self.docs / "report.md"
        report.write_text("# 調査報告書\n\n## 結論\n[旧図](missing.png) と "
                          "[参照のみ](figures/booking-model.png) と [外部](https://example.test/diagram.png)\n\n"
                          "![対象画像](figures/booking-flow.png)\n", encoding="utf-8")
        self.export(report)
        with ZipFile(self.books / "調査報告書.xlsx") as book:
            self.assertEqual(len([n for n in book.namelist() if n.startswith("xl/media/")]), 1)
            contents = "".join(self.worksheet(book, "調査結果").itertext())
            for reference in ("missing.png", "figures/booking-model.png", "https://example.test/diagram.png"):
                self.assertIn(reference, contents)

    def test_not_applicable_flow_ignores_a_retired_local_reference(self):
        self.replace(self.basic, "| 必要 | 受付後に予約成立・競合の分岐がある。", "| **不要** | フローは変更しない。")
        self.replace(self.basic, "booking-flow.png", "retired.png")
        self.export(self.basic)
        with ZipFile(self.books / "基本設計書.xlsx") as book:
            self.assertEqual(len([n for n in book.namelist() if n.startswith("xl/media/")]), 1)

    def test_only_the_sequence_column_supplies_the_feature_drawing(self):
        self.replace(self.detail, "登録成功時にIDを返す。", "登録成功時にIDを返す。[証跡](figures/booking-flow.png)")
        self.export(self.detail)
        with ZipFile(self.books / "詳細設計書.xlsx") as book:
            self.assertEqual(len([n for n in book.namelist() if n.startswith("xl/media/")]), 2)

    def test_same_and_external_markdown_anchors_draw_in_the_feature_sheet(self):
        # Keep CLI, source lookup, figure placement and serialization real. Only replace the external renderer.
        runner = self.root / "export-placement.py"
        metadata = self.exporter.read_text(encoding="utf-8").split('"""', 1)[0]
        runner.write_text(metadata + "import sys\nfrom pathlib import Path\n"
                          "sys.path.insert(0, str(Path(__file__).parent / '.compass/documents/scripts'))\n"
                          "import excel_figures, export_excel\n"
                          "def draw(source):\n"
                          "    assert b'UI->>API: reserve()' in source\n"
                          "    return (Path(__file__).parent / 'docs/figures/booking-sequence.png').read_bytes()\n"
                          "excel_figures.render_mermaid = export_excel.render_mermaid = draw\n"
                          "export_excel.main()\n", encoding="utf-8")
        figure = "\n## 添付図\n\n### 予約登録\n\n```mermaid\nsequenceDiagram\n    UI->>API: reserve()\n```\n"
        original = self.detail.read_text(encoding="utf-8")
        (self.docs / "figures/notes.md").write_text(figure, encoding="utf-8")
        for reference in ("#予約登録", "figures/notes.md#予約登録"):
            with self.subTest(reference=reference):
                document = original.replace("figures/booking-sequence.png", reference)
                self.detail.write_text(document + (figure if reference.startswith("#") else ""), encoding="utf-8")
                self.export(self.detail, entry=runner)
                with ZipFile(self.books / "詳細設計書.xlsx") as book:
                    self.assertIsNotNone(self.worksheet(book, "機能別シーケンス").find(".//{*}drawing"))

    def test_wide_figure_and_following_text_fit_the_print_range_at_full_size(self):
        width, height = 1400, 650

        def chunk(tag, data):
            return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data))

        pixels = (b"\0" + b"\x11" * 6 + b"\xff" * (width - 12) + b"\x11" * 6) * height
        header = struct.pack(">IIBBBBB", width, height, 8, 0, 0, 0, 0)
        (self.docs / "wide.png").write_bytes(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header)
                                            + chunk(b"IDAT", zlib.compress(pixels)) + chunk(b"IEND", b""))
        document = self.docs / "layout.md"
        for name, table in (("図だけ", ""), ("狭い表", "| ID |\n| --- |\n| A |\n\n")):
            with self.subTest(sheet=name):
                document.write_text(f"# 図の配置\n\n## {name}\n\n{table}![全体図](wide.png)\n\n次の説明\n",
                                    encoding="utf-8")
                self.export(document)
                with ZipFile(self.books / "図の配置.xlsx") as book:
                    sheet = self.worksheet(book, name)
                    drawing = ElementTree.fromstring(book.read("xl/drawings/drawing1.xml"))
                    extent = drawing.find(".//{*}oneCellAnchor/{*}ext")
                    self.assertEqual((int(extent.get("cx")), int(extent.get("cy"))), (width * 9525, height * 9525))
                    anchor = int(drawing.findtext(".//{*}from/{*}row")) + 1
                    rows = sheet.findall(".//{*}row")
                    later = next(int(r.get("r")) for r in rows if "次の説明" in "".join(r.itertext()))
                    reserved = sum(float(r.get("ht", 0)) for r in rows if anchor <= int(r.get("r")) < later)
                    self.assertGreaterEqual(reserved, height * 0.75)
                    print_areas = ElementTree.fromstring(book.read("xl/workbook.xml")).findall(".//{*}definedName")
                    area = next((a.text for a in print_areas if a.get("name") == "_xlnm.Print_Area" and name in a.text), "")
                    self.assertRegex(area, r"\$A\$1:\$[A-Z]+\$\d+")
                    col, end = re.search(r":\$([A-Z]+)\$(\d+)", area).groups()
                    count = 0
                    for letter in col:
                        count = count * 26 + ord(letter) - ord("A") + 1
                    saved_width = sum(float(c.get("width")) * (min(int(c.get("max")), count) - int(c.get("min")) + 1)
                                      for c in sheet.findall(".//{*}col") if int(c.get("min")) <= count)
                    self.assertGreaterEqual(saved_width * 7, width)
                    self.assertGreaterEqual(int(end), later)
                    self.assertEqual(sheet.find("{*}pageSetup").get("scale"), "100")
