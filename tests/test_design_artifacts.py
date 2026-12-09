"""Exercise installed design review with real phase documents."""

import base64
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from shutil import copytree


ROOT = Path(__file__).resolve().parents[1]
SETUP = ROOT / "plugins/compass/skills/compass-setup/scripts/setup.py"
FIXTURES = ROOT / "tests/fixtures/decision_workflow"
DETAIL = "detailed-design"
FEATURE = "## 機能別の実装仕様（必須）"
PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=")


class DesignArtifactTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.env = {**os.environ, "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8",
                    "PYTHONDONTWRITEBYTECODE": "1"}
        self.call(sys.executable, SETUP, "--project", self.root)
        copytree(FIXTURES, self.root / "docs")
        self.scripts = self.root / ".compass/documents/scripts"
        self.doc = self.root / "docs/detailed-design.md"

    def call(self, *args, expected=0):
        result = subprocess.run([str(a) for a in args], cwd=self.root, env=self.env, timeout=90,
                                capture_output=True, encoding="utf-8")
        self.assertEqual(result.returncode, expected, result.stdout + result.stderr)
        return result.stdout + result.stderr

    def gate(self, *args, expected=0):
        return self.call("uv", "run", self.scripts / "check_phase_gate.py", *args, "--work-id", "design",
                         expected=expected)

    def start_detail(self):
        self.gate("start", "--mode", "production", "--scope", DETAIL, "--phase", DETAIL)

    def finish_detail(self, expected=0):
        return self.gate("finish", "--phase", DETAIL, "--review", "confirmed",
                         "--document", self.doc, "--evidence", self.doc, expected=expected)

    def test_overview_alone_cannot_pass_detailed_design(self):
        text = self.doc.read_text(encoding="utf-8").partition(FEATURE)[0]
        self.doc.write_text(text, encoding="utf-8")
        self.start_detail()
        self.assertIn("機能別の実装仕様", self.finish_detail(expected=1))

    def test_basic_flow_and_er_are_conditional_and_select_the_right_notation(self):
        phase = "basic-design"
        path = self.root / "docs/basic-design.md"
        self.gate("start", "--mode", "production", "--scope", phase, "--phase", phase)
        finish = ("finish", "--phase", phase, "--review", "confirmed", "--document", path, "--evidence", path)
        self.assertIn("通過", self.gate(*finish))
        original = path.read_text(encoding="utf-8")
        path.write_text(original.replace("figures/booking-flow.mmd", "figures/booking-model.mmd"), encoding="utf-8")
        self.assertIn("フロー図", self.gate(*finish, expected=1))
        path.write_text(original.replace("必要 | 受付後に予約成立・競合の分岐がある。 | [受付の分岐](figures/booking-flow.mmd)",
                                         "不要 | このレビューではデータの関係だけを変更する。 | "), encoding="utf-8")
        self.assertIn("通過", self.gate(*finish))

    def test_gate_keeps_versions_of_sequence_and_db_annex(self):
        self.start_detail()
        self.assertIn("通過", self.finish_detail())
        for name in ("figures/booking-sequence.mmd", "database-design.md", "figures/booking-model.mmd"):
            with self.subTest(name=name):
                asset = self.doc.parent / name
                before = asset.read_bytes()
                asset.write_bytes(before + b"\n")
                try:
                    status = self.gate("status")
                    self.assertIn("保留", status)
                    self.assertIn(name, status)
                finally:
                    asset.write_bytes(before)

    def test_wrong_diagram_type_and_incomplete_database_are_reported(self):
        self.start_detail()
        (self.doc.parent / "figures/booking-sequence.mmd").write_text("flowchart LR\nA-->B\n", encoding="utf-8")
        (self.doc.parent / "database-design.md").write_text("# DB設計付表\n", encoding="utf-8")
        output = self.finish_detail(expected=1)
        self.assertIn("シーケンス", output)
        self.assertIn("テーブル・属性", output)

    def test_model_figure_rejects_temporal_notation_and_empty_interactions(self):
        self.start_detail()
        figs = self.doc.parent / "figures"
        seq = figs / "booking-sequence.mmd"
        (figs / "booking-model.mmd").write_bytes(seq.read_bytes())
        for source in ("sequenceDiagram\nNote over A: text ->> is not a call\n",
                       "sequenceDiagram\nA->>B\n"):
            seq.write_text(source, encoding="utf-8")
            errors = self.finish_detail(expected=1)
            self.assertIn("データモデル図", errors)
            self.assertIn("呼び出しとメッセージ", errors)

    def test_corrupt_rendered_picture_blocks_phase_completion(self):
        self.start_detail()
        image = self.doc.parent / "figures/bad.png"
        image.write_bytes(PNG[:33])
        original = self.doc.read_text(encoding="utf-8")
        self.doc.write_text(original.replace("figures/booking-sequence.mmd", "figures/bad.png"), encoding="utf-8")
        self.assertIn("画像", self.finish_detail(expected=1))

    def test_feature_coverage_rejects_an_unmapped_design_unit(self):
        self.start_detail()
        original = self.doc.read_text(encoding="utf-8")
        self.doc.write_text(original.replace("| F-01 予約登録 | D-07 |", "| F-01 予約登録 | D-99 |"),
                            encoding="utf-8")
        errors = self.finish_detail(expected=1)
        self.assertIn("D-07", errors)
        self.assertIn("D-99", errors)

    def test_every_scoped_feature_needs_an_implementation_and_sequence(self):
        self.start_detail()
        original = self.doc.read_text(encoding="utf-8")
        self.doc.write_text(original.replace("| 対象機能 ID | F-01 |", "| 対象機能 ID | F-01、F-02 |"),
                            encoding="utf-8")
        self.assertIn("対象機能 F-02", self.finish_detail(expected=1))

    def test_existing_database_used_without_changes_does_not_require_an_annex(self):
        self.start_detail()
        old = self.doc.read_text(encoding="utf-8")
        self.doc.write_text(old.replace("必要 | 有効な備品予約の一意制約を新設する。 | [DB設計付表](database-design.md)",
                                        "不要 | 今回は既存の一意制約を利用する実行時の例外処理のみ変更する。 | "),
                            encoding="utf-8")
        (self.doc.parent / "database-design.md").unlink()
        self.assertIn("通過", self.finish_detail())
