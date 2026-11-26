"""Exercise the cost-estimate workbook distributed to consumer projects."""

import json
import os
import subprocess
import unittest
from pathlib import Path
from xml.etree import ElementTree
from zipfile import ZipFile


ROOT = Path(__file__).resolve().parents[1]
REFERENCES = ROOT / "plugins/compass/skills/compass-setup/assets/compass/workflow/phase/investigation/references"
WORKBOOK = REFERENCES / "cost-estimate.xlsx"

# Run the actual Excel formulas with test-only dependencies, in an isolated uv environment.
RECALCULATE = """
import json, sys
from pathlib import Path
import formulas

path = Path(sys.argv[1])
model = formulas.ExcelModel().loads(str(path)).finish()

def address(sheet, cell):
    return f"'[{path.name}]{sheet}'!{cell}"

results = []
for sample in json.load(sys.stdin):
    inputs = {address(sheet, cell): value for sheet, cell, value in sample}
    outputs = [address('試算結果', f'B{row}') for row in range(6, 10)]
    calculated = model.calculate(inputs=inputs, outputs=outputs)
    results.append([calculated[cell].value.item() for cell in outputs])
print(json.dumps(results))
"""


class CostEstimateTests(unittest.TestCase):
    def test_template_and_report_use_one_month(self):
        with ZipFile(WORKBOOK) as package:
            names = [entry for entry in package.namelist()
                     if entry == "xl/sharedStrings.xml" or entry.startswith("xl/worksheets/sheet")]
            cells = "\n".join(" ".join(ElementTree.fromstring(package.read(name)).itertext()) for name in names)
        guide = (REFERENCES / "cost-estimate.md").read_text(encoding="utf-8")
        report_header = next(line for line in guide.splitlines() if line.startswith("| 比較案 |"))
        for source, text in (("Excel", cells), ("報告書", report_header)):
            with self.subTest(source=source):
                self.assertTrue("平常月額" in text, "平常月額の項目がない")
                for label in ("繁忙", "試作"):
                    self.assertFalse(label in text, f"{label}の項目が残っている")

    def test_monthly_usage_annual_contract_and_setup_cost_recalculate(self):
        recurring = [
            ("料金台帳", "B6", "A"), ("料金台帳", "H6", "月次"),
            ("料金台帳", "J6", 100), ("料金台帳", "K6", "JPY"), ("使用量", "C6", "直接入力"),
        ]
        annual_and_setup = [
            ("料金台帳", "B7", "A"), ("料金台帳", "H7", "年額"), ("料金台帳", "J7", 1200),
            ("料金台帳", "K7", "JPY"), ("使用量", "C7", "固定1"),
            ("料金台帳", "B45", "A"), ("料金台帳", "H45", "初期"), ("料金台帳", "J45", 5000),
            ("料金台帳", "K45", "JPY"), ("使用量", "H45", 1),
        ]
        cases = [
            ("未登録", [], ["未登録"] * 4),
            ("平常月", recurring + [("使用量", "G6", 2)], [200, 2400, 0, 2400]),
            ("使用量変更", recurring + [("使用量", "G6", 5)], [500, 6000, 0, 6000]),
            ("年払いと初期費用", recurring + [("使用量", "G6", 2)] + annual_and_setup,
             [300, 3600, 5000, 8600]),
            ("月次使用量ゼロ", recurring + [("使用量", "G6", 0)] + annual_and_setup,
             [100, 1200, 5000, 6200]),
            ("月次使用量が未入力", recurring, ["要確認", "要確認", 0, "要確認"]),
        ]
        run = subprocess.run(
            ["uv", "run", "--with", "formulas==1.3.3", "--with", "openpyxl==3.1.5",
             "python", "-X", "utf8", "-c", RECALCULATE, str(WORKBOOK)],
            input=json.dumps([inputs for _, inputs, _ in cases]), capture_output=True,
            encoding="utf-8", env={**os.environ, "PYTHONUTF8": "1"}, timeout=90,
        )
        self.assertEqual(run.returncode, 0, run.stderr)
        observed = json.loads(run.stdout)
        self.assertEqual(len(observed), len(cases))
        for (label, _, expected), result in zip(cases, observed):
            with self.subTest(label=label):
                self.assertEqual(result, expected)


if __name__ == "__main__":
    unittest.main()
