"""Check the Markdown cost-estimate guidance used by investigation."""

import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
GUIDE = ROOT / "plugins/compass/skills/compass-setup/assets/compass/workflow/phase/investigation/references/cost-estimate.md"


class CostEstimateTests(unittest.TestCase):
    def test_report_compares_one_normal_month_and_preserves_annual_totals(self):
        guide = GUIDE.read_text(encoding="utf-8")
        report_header = next(line for line in guide.splitlines() if line.startswith("| 比較案 |"))
        for field in ("平常月額", "年間運用費", "初期費用", "初年度総額"):
            self.assertIn(field, report_header)
        self.assertIn("年間運用費は平常月額の12か月分", guide)
        self.assertIn("年間運用費と初期費用の合計", guide)
        self.assertNotIn("繁忙", report_header)


if __name__ == "__main__":
    unittest.main()
