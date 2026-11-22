"""Exercise persisted upstream-ID checks through the installed phase gate CLI."""

import hashlib
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SETUP = ROOT / "plugins/compass/skills/compass-setup/scripts/setup.py"
PHASE = "system-testing"


class TargetGateTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.project = Path(temp.name)
        self.env = {**os.environ, "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"}
        subprocess.run([sys.executable, str(SETUP), "--project", str(self.project)],
                       env=self.env, check=True, capture_output=True)
        self.gate = self.project / ".compass/documents/scripts/check_phase_gate.py"
        self.original = self.project / "顧客の要件.csv"
        self.original.write_text("項目,期待結果\n受付,画面が開く\n", encoding="utf-8")
        self.mapping = self.project / "条件対応.md"

    def command(self, verb, *args, expected=0):
        if verb == "start" and "--phase" in args and args[args.index("--phase") + 1] == PHASE:
            args = (*args, "--no-external")
        result = subprocess.run(
            ["uv", "run", str(self.gate), verb, "--work-id", "W", *map(str, args)],
            cwd=self.project, env=self.env, text=True, encoding="utf-8", capture_output=True,
        )
        output = result.stdout + result.stderr
        self.assertEqual(result.returncode, expected, output)
        return output

    def start(self, target, source, *extra, expected=0):
        return self.command("start", "--phase", PHASE, "--mode", "production", "--scope", PHASE,
                            "--target-id", target, "--input-evidence", source, *extra, expected=expected)

    def map_row(self, state, who, place="2行目の受付"):
        version = hashlib.sha256(self.original.read_bytes()).hexdigest()
        self.mapping.write_text(
            "## 試験対象IDの照合\n\n"
            "| 対象 ID | 上流資料 | 資料の版（SHA-256） | 該当箇所 | 照合状態 | 照合者 |\n"
            "| --- | --- | --- | --- | --- | --- |\n"
            f"| AC-01 | {self.original.name} | {version} | {place} | {state} | {who} |\n",
            encoding="utf-8",
        )

    def test_unknown_target_holds_then_a_correct_declaration_can_start(self):
        source = self.project / "独自書式.md"
        source.write_text("# 利用部門の受入基準\n\nAC-01: 画面が開く。\n", encoding="utf-8")
        hold = self.start("AC-99", source.name, expected=1)
        self.assertIn("AC-99", hold)
        self.assertIn("保留", self.command("status"))
        plan = self.project / "誤記の計画.md"
        plan.write_text("## 試験ケース（必須）\n\n"
                        "| ケース ID・項目名 | 要件定義の条件 ID・項目名 | 利用者・利用シナリオ | 前提 | 手順 | 期待結果 |\n"
                        "| --- | --- | --- | --- | --- | --- |\n| T1 | AC-99 | 受付 | - 受付担当でログイン済み | 1. 受付を開く | - 受付画面を表示 |\n",
                        encoding="utf-8")
        self.command("test-plan", "--version", "v1", "--document", plan.name, expected=1)
        self.assertIn("自動照合", self.start("AC-01", source.name))
        status = self.command("status")
        self.assertIn("AC-01", status)
        self.assertIn(source.name, status)

    def test_nonstandard_evidence_needs_review_and_keeps_who_and_where(self):
        self.map_row("確認待ち", "担当未定")
        hold = self.start("AC-01", self.original.name, "--target-map", self.mapping.name, expected=1)
        self.assertIn("AC-01", hold)
        self.map_row("確認済み", "山田")
        self.start("AC-01", self.original.name, "--target-map", self.mapping.name)
        status = self.command("status")
        for detail in ("手動照合済み", "山田", "2行目の受付", self.original.name, self.mapping.name):
            self.assertIn(detail, status)

        self.original.write_text("項目,期待結果\n印刷,帳票を出す\n", encoding="utf-8")
        self.assertIn("保留", self.command("status"))
        self.assertIn("AC-01", self.start("AC-01", self.original.name, "--target-map",
                                          self.mapping.name, expected=1))
        self.assertIn("保留", self.command("status"))

    def test_changed_mapping_cannot_be_used_to_begin_a_trial(self):
        self.map_row("確認済み", "山田")
        self.start("AC-01", self.original.name, "--target-map", self.mapping.name)
        self.map_row("確認待ち", "佐藤")
        status = self.command("status")
        self.assertIn("保留", status)
        self.assertIn(self.mapping.name, status)
        error = self.command("test-begin", "--phase", PHASE, "--case-id", "T1", "--version", "v1",
                             "--operation", "画面を開く", expected=1)
        self.assertIn(self.mapping.name, error)

    def test_retrial_preserves_each_reviewers_original_location(self):
        self.original.write_text("項目,期待結果\n受付,画面を開く\n登録,記録を保存する\n", encoding="utf-8")
        doc = self.project / "試験.md"
        doc.write_text("## 試験ケース（必須）\n\n"
                       "| ケース ID・項目名 | 要件定義の条件 ID・項目名 | 利用者・利用シナリオ | 前提 | 手順 | 期待結果 |\n"
                       "| --- | --- | --- | --- | --- | --- |\n| T1 | AC-01 | 受付 | - 受付担当でログイン済み | 1. 受付を開く | - 受付画面を表示 |\n",
                       encoding="utf-8")
        (self.project / "screen.xhtml").write_text("<html><h1>受付</h1></html>", encoding="utf-8")
        inspect_screen = ("import json,os,xml.etree.ElementTree as ET;"
                          "title=ET.parse('screen.xhtml').findtext('h1');assert title=='受付';"
                          "print('RDC-OBSERVATION '+json.dumps(dict(run=os.environ['RDC_RUN_ID'],"
                          "case=os.environ['RDC_CASE_ID'],actual='画面見出し '+title)))")
        for reviewer, place, attempt in (("初回担当", "2行目", 1), ("変更担当", "3行目", 2)):
            self.map_row("確認済み", reviewer, place)
            self.start("AC-01", self.original.name, "--target-map", self.mapping.name)
            if attempt == 1:
                self.command("test-plan", "--version", "v1", "--document", doc.name)
            self.command("test-run", "--phase", PHASE, "--version", "v1", "--case-id", "T1",
                         *(["--reason", "上流の照合箇所を変更"] if attempt == 2 else []),
                         "--", sys.executable, "-c", inspect_screen)
        report = self.command("test-report", "--phase", PHASE)
        for run, reviewer, place in (("RUN-000001", "初回担当", "2行目"), ("RUN-000002", "変更担当", "3行目")):
            row = next(line for line in report.splitlines() if line.startswith(f"| {run} |"))
            self.assertIn(reviewer, row)
            self.assertIn(place, row)

    def test_approved_upstream_and_custom_attachment_can_be_used_together(self):
        standard = self.project / "受け入れ条件.md"
        standard.write_text("## 受け入れ条件（本番必須）\n\n| 条件 ID・項目名 | 期待結果 |\n"
                            "| --- | --- |\n| STD-1 | 起動 |\n| STD-2 | 終了 |\n", encoding="utf-8")
        scope = ["requirements-definition", PHASE]
        state = {"mode": "production", "scope": scope, "status": "通過", "targets": [], "inputs": {},
                 "documents": {standard.name: hashlib.sha256(standard.read_bytes()).hexdigest()}}
        dbfile = self.project / ".compass/records/phase-gates.sqlite3"
        with closing(sqlite3.connect(dbfile)) as db, db:
            db.execute("CREATE TABLE phase_gates(work_id TEXT, phase TEXT, value TEXT, PRIMARY KEY(work_id,phase))")
            db.execute("INSERT INTO phase_gates VALUES (?,?,?)", ("W", scope[0], json.dumps(state)))
        self.map_row("確認済み", "佐藤")
        output = self.command("start", "--mode", "production", "--scope", ",".join(scope), "--phase", PHASE,
                              "--target-id", "STD-1", "--target-id", "AC-01", "--input-evidence",
                              self.original.name, "--target-map", self.mapping.name)
        self.assertIn("自動照合", output)
        self.assertIn("手動照合済み", output)
        self.assertIn("佐藤", output)

    def test_legacy_unverified_gate_is_not_forward_authorization(self):
        source = self.project / "独自書式.md"
        source.write_text("# 利用部門の受入基準\n\nAC-01: 起動する。\n", encoding="utf-8")
        database = self.project / ".compass/records/phase-gates.sqlite3"
        legacy = {"mode": "production", "scope": [PHASE, "release"], "targets": ["AC-99"],
                  "inputs": {source.name: hashlib.sha256(source.read_bytes()).hexdigest()}, "status": "通過"}
        with closing(sqlite3.connect(database)) as db, db:
            db.execute("CREATE TABLE phase_gates(work_id TEXT, phase TEXT, value TEXT, PRIMARY KEY(work_id,phase))")
            db.execute("INSERT INTO phase_gates VALUES (?,?,?)", ("W", PHASE, json.dumps(legacy)))
        status = self.command("status")
        self.assertIn("保留", status)
        self.assertIn("AC-99", status)
        self.command("start", "--phase", "release", "--mode", "production",
                     "--scope", PHASE + ",release", expected=1)
