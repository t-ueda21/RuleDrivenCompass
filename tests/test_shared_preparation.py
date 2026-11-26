"""Exercise shared fixture checks through the installed Compass commands."""

import hashlib
import json
import os
import re
import sqlite3
import subprocess
import sys
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing

import test_first_results as trials
from test_excel_books import workbook_contents
from test_plugin_setup import SETUP


class SharedPreparationTests(unittest.TestCase):
    def setUp(self):
        source = trials.FirstResultTests()
        source.setUp()
        self.addCleanup(source.doCleanups)
        self.root = source.root
        self.fixture = source
        self.doc = source.document(trials.PHASE, ["C1", "C2", "C3"])
        subprocess.run([sys.executable, str(SETUP), "--project", str(self.root)], check=True, capture_output=True)
        self.scripts = self.root / ".compass/documents/scripts"
        self.records = self.root / ".compass/records"
        self.script = self.root / "fixture.py"
        self.script.write_text(
            "from pathlib import Path\n"
            "with Path('launches').open('a') as out: out.write('x')\n"
            "print('stock.csv missing')\n"
            "raise SystemExit(1 if not Path('stock.csv').exists() else 0)\n", encoding="utf-8",
        )
        self.definition = {"phase": trials.PHASE, "id": "stock", "cases": ["C1", "C2"],
                           "command": [sys.executable, "fixture.py"], "inputs": ["fixture.py"]}
        self.gate("start", "--phase", trials.PHASE, "--mode", "production", "--scope", trials.PHASE,
                  "--target-id", "T1", "--input-evidence", "spec.md", "--no-external")

    def cli(self, script, *args, expected=0):
        proc = subprocess.run(
            ["uv", "run", str(self.scripts / script), *map(str, args)], cwd=self.root,
            env={**os.environ, "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"}, capture_output=True,
            encoding="utf-8", timeout=45,
        )
        output = proc.stdout + proc.stderr
        if expected is not None:
            self.assertEqual(proc.returncode, expected, output)
        return output

    def gate(self, name, *args, work="W", **kwargs):
        return self.cli("check_phase_gate.py", name, "--work-id", work, *args, **kwargs)

    def plan(self, definition=None, **kwargs):
        return self.gate("test-plan", "--document", self.doc.name, "--version", "v1",
                         "--shared-preparation", definition or json.dumps(self.definition), **kwargs)

    def prepare(self, *args, version="v1", **kwargs):
        return self.gate("test-prepare", "--phase", trials.PHASE, "--group", "stock",
                         "--version", version, *args, **kwargs)

    def product(self, case, *args, version="v1", code="print('product')", **kwargs):
        return self.gate("test-run", "--phase", trials.PHASE, "--case-id", case, "--version", version,
                         *args, "--", sys.executable, "-c", code, **kwargs)

    def rows(self, section):
        ledger = (self.records / "integration-testing-defect-log.md").read_text(encoding="utf-8")
        return trials.table_records(trials.sections(ledger)[section])

    def defect(self, action, key, *args, **kwargs):
        return self.cli("defect_tracking.py", action, "--work-id", "W", "--id", key, *args, **kwargs)

    def test_compacting_a_registered_input_preserves_the_plan_fixture_and_in_progress_attempt(self):
        path = self.records / "issue-log.md"
        path.write_text("## 課題一覧\n\n| 課題 ID | 状態 |\n| --- | --- |\n| Q-090 | 未照会 |\n", encoding="utf-8")
        name = path.relative_to(self.root).as_posix()
        old_hash = hashlib.sha256(path.read_bytes()).hexdigest()
        self.definition["inputs"].append(name)
        args = ("--document", self.doc.name, "--version", "v1", "--baseline", name,
                "--shared-preparation", json.dumps(self.definition))
        self.gate("test-plan", *args)
        (self.root / "stock.csv").write_text("in stock\n")
        self.prepare()
        self.gate("test-begin", "--phase", trials.PHASE, "--case-id", "C1", "--version", "v1", "--operation", "数量確認")
        self.cli("issue_log.py", "compact", "--project", self.root)
        new_hash = hashlib.sha256(path.read_bytes()).hexdigest()
        self.assertNotEqual(old_hash, new_hash)
        self.gate("test-plan", *args)
        self.assertIn("PREP-000001", self.prepare())
        self.assertEqual((self.root / "launches").read_text(), "x")
        result = self.gate("test-result", "--run-id", "RUN-000001", "--outcome", "合格",
                           "--actual", "在庫数の一致を確認", "--evidence", "run.log")
        self.assertIn("合格", result)
        self.assertIn("合格", self.product("C2"))
        with closing(sqlite3.connect(self.records / "phase-gates.sqlite3")) as conn:
            versions = [json.loads(row[0])["baseline"][name]
                        for row in conn.execute("SELECT data FROM test_attempts ORDER BY id")]
            self.assertEqual(versions, [old_hash, new_hash])
        with path.open("a", encoding="utf-8") as file:
            file.write("\n手書きメモ\n")
        self.gate("test-plan", *args, expected=1)
        self.prepare(expected=1)
        self.assertIn("固定したファイルが変更", self.product("C3", expected=1))

    def test_failed_fixture_links_only_explicit_confirmations_and_resolves_once(self):
        self.plan()
        self.product("C1", code="open('unexpected','w')", expected=1)
        failed = self.prepare(expected=1)
        prep = re.search(r"PREP-\d+", failed).group()
        self.assertIn("終了コード 1", failed)
        self.assertIn(prep, self.prepare(expected=1))
        self.assertEqual((self.root / "launches").read_text(), "x")
        self.assertFalse((self.root / "unexpected").exists())
        overview = self.rows("不具合一覧")
        self.assertEqual(len(overview), 1)
        self.assertIn("C1", overview[0]["ケース ID"])
        self.assertIn("C2", overview[0]["ケース ID"])
        self.assertEqual(overview[0]["ケース初回 RUN"], "")
        self.assertIn("| 初回 | 3 | 0 | 0 | 0 | 0 | 3 | 0 |", self.gate("test-report"))
        first = self.prepare("--confirm-case", "C2")
        key = re.search(r"D-\d+", first).group()
        self.assertIn(key, self.prepare("--confirm-case", "C2"))
        self.assertIn("| 初回 | 3 | 0 | 0 | 0 | 1 | 2 | 0 |", self.gate("test-report"))
        self.assertIn("初回一巡", self.prepare("--reason", "準備を再確認", expected=1))
        self.product("C3")
        self.assertIn(key, self.prepare("--confirm-case", "C1"))
        overview = self.rows("不具合一覧")
        self.assertEqual([row["不具合 ID"] for row in overview], [key])
        self.assertEqual({r["ケース ID"] for r in self.rows("観測と再試験") if r["RUN"].startswith("RUN-")},
                         {"C1", "C2"})
        with closing(sqlite3.connect(self.records / "phase-gates.sqlite3")) as conn:
            blocked = [json.loads(data) for data, in conn.execute("SELECT data FROM test_results")
                       if json.loads(data)["outcome"] == "実施不能"]
        self.assertEqual(len(blocked), 2)
        self.assertEqual(len({(r["actual"], r["hash"]) for r in blocked}), 1)
        self.defect("diagnose", key, "--category", "試験データ", "--cause", "stock.csv の配布漏れ",
                    "--evidence", "run.log")
        self.defect("fix", key, "--change", "DATA-12 stock.csv を配布", "--version", "v2", "--evidence", "run.log")
        (self.root / "stock.csv").write_text("sku,count\na,0\n")
        self.product("C1", "--reason", "試験データを配布", version="v2", expected=1)
        self.prepare("--reason", "試験データを配布", version="v2")
        self.prepare("--reason", "試験データを配布", version="v2")
        self.assertEqual((self.root / "launches").read_text(), "xx")
        again = []
        for case in ("C2", "C1"):
            output = self.product(case, "--reason", "試験データを配布", version="v2")
            again.append(re.search(r"RUN-\d+", output).group())
        self.defect("resolve", key, "--retest", again[0], expected=1)
        self.defect("resolve", key, "--retest", again[0], "--retest", again[1])
        self.assertEqual(self.rows("不具合一覧")[0]["状態"], "解決")
        report = self.gate("test-report")
        self.assertIn("| 初回 | 3 | 1 | 0 | 0 | 2 | 0 | 0 |", report)
        self.assertIn("| 最終 | 3 | 3 | 0 | 0 | 0 | 0 | 0 |", report)
        self.cli("export_excel.py", "--defects")
        books = self.root / "books"
        self.assertEqual({p.name for p in books.glob("*.xlsx")},
                         {f"{phase}不具合管理表.xlsx" for phase in ("単体試験", "結合試験", "総合試験")})
        for phase in ("単体試験", "結合試験", "総合試験"):
            sheets, contents = workbook_contents(books / f"{phase}不具合管理表.xlsx")
            self.assertEqual(sheets, ["タイトル", "変更履歴", "不具合一覧", "観測・再試験", "処置履歴"])
            self.assertEqual(prep in contents, phase == "結合試験")
            self.assertEqual(key in contents, phase == "結合試験")

    def test_cached_success_is_scoped_and_product_assertion_is_separate(self):
        (self.root / "stock.csv").write_text("sku,count\na,0\n")
        manifest = self.root / "preparation.json"
        manifest.write_text(json.dumps(self.definition), encoding="utf-8")
        self.plan(manifest.name)
        with ThreadPoolExecutor(max_workers=2) as pool:
            replies = list(pool.map(lambda _: self.prepare("--environment", "mock", expected=None), range(2)))
        self.assertTrue(all("PREP-000001" in message for message in replies), replies)
        self.assertEqual((self.root / "launches").read_text(), "x")
        self.product("C1", "--environment", "live", expected=1)
        self.product("C1", "--environment", "mock", code="raise SystemExit(1)", expected=1)
        self.assertEqual(self.rows("不具合一覧")[0]["観測判定"], "不合格")
        self.assertEqual(self.rows("不具合一覧")[0]["ケース ID"], "C1")
        self.script.write_text("print('new setup')\n")
        self.product("C2", "--environment", "mock", code="open('unexpected','w')", expected=1)
        self.assertFalse((self.root / "unexpected").exists())
        self.product("C3")

    def test_launch_failure_and_wrong_scope_are_recorded_without_case_runs(self):
        single = {**self.definition, "cases": ["C1"]}
        self.plan(json.dumps(single), expected=1)
        bad = {**self.definition, "cases": ["C1", "UNKNOWN"]}
        self.plan(json.dumps(bad), expected=1)
        self.definition["command"] = [str(self.root / "missing-program")]
        self.plan()
        failed = self.prepare(expected=1)
        self.assertIn("起動", failed)
        self.prepare("--confirm-case", "C3", expected=1)
        self.assertIn("| 初回 | 3 | 0 | 0 | 0 | 0 | 3 | 0 |", self.gate("test-report"))
        with closing(sqlite3.connect(self.records / "phase-gates.sqlite3")) as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM test_attempts").fetchone()[0], 0)
        for case in ("C1", "C2"):
            self.prepare("--confirm-case", case)
        self.product("C3")
        corrected = ("--reason", "準備コマンドのパスを訂正", "--", sys.executable, "-c", "print('fixture ready')")
        self.prepare(*corrected, version="v2")
        self.assertIn("PREP-000002", self.prepare(*corrected, version="v2"))
        self.product("C1", "--reason", "準備コマンドを訂正", version="v2")

    def test_shared_probe_cannot_substitute_for_required_real_run_evidence(self):
        work = "required-live"
        inventory = {"work_id": work, "resources": [{
            "id": "EXT-1", "kind": "device", "target": "在庫確認端末 QA-02", "owner": "端末担当",
            "phase": trials.PHASE, "by": "case", "subject": "C1", "required_environment": "device",
            "state": "ready", "observed_environment": "device", "checked_on": "2020-01-01", "evidence": "run.log",
        }]}
        (self.root / "resources.json").write_text(json.dumps(inventory), encoding="utf-8")
        self.gate("readiness-review", "--inventory", "resources.json", "--reviewer", "端末担当", work=work)
        self.gate("start", "--phase", trials.PHASE, "--mode", "production", "--scope", trials.PHASE,
                  "--target-id", "T1", "--input-evidence", "spec.md", work=work)
        self.plan(work=work)
        self.prepare("--environment", "mock", work=work, expected=1)
        wrong = self.prepare("--environment", "mock", "--confirm-case", "C1", work=work, expected=1)
        self.assertIn("必須環境", wrong)
        (self.root / "stock.csv").write_text("current inventory\n")
        self.prepare("--environment", "device", work=work)
        incomplete = self.product("C1", "--environment", "device", work=work, expected=1)
        self.assertIn("判定不能", incomplete)
        self.assertIn("RDC-EXTERNAL", incomplete)

    def test_repaired_later_version_without_confirmations_keeps_three_real_first_runs(self):
        (self.root / "stock.csv").write_text("inventory\n")
        self.plan()
        self.prepare()
        for case in ("C1", "C2", "C3"):
            self.product(case)
        before = self.gate("test-report")
        self.assertIn("| 初回 | 3 | 3 | 0 | 0 | 0 | 0 | 0 |", before)
        (self.root / "stock.csv").unlink()
        reason = ("--reason", "v2 向けの準備を確認")
        self.prepare(*reason, version="v2", expected=1)
        self.assertIn("PREP-000001", self.prepare())  # v1 still has its own successful proof.
        (self.root / "stock.csv").write_text("v2 inventory\n")
        self.prepare("--reason", "v2 データを配布", version="v2")
        self.assertEqual(self.gate("test-report"), before)
        overview = self.rows("不具合一覧")
        self.assertEqual([(r["不具合 ID"], r["ケース初回 RUN"], r["状態"]) for r in overview],
                         [("PREP-000002", "", "再準備済み")])
        self.assertTrue(any("PREP-000003" in r["実際の操作"] and r["判定"] == "共通準備成功"
                            for r in self.rows("観測と再試験")))
        self.fixture.document(trials.PHASE, ["C1", "C2", "C3"], trials.sections(before), "RUN-000001")
        self.gate("finish", "--phase", trials.PHASE, "--document", self.doc.name,
                  "--evidence", "spec.md", "--review", "confirmed")

    def test_resolve_verifies_only_confirmed_cases_in_the_affected_environment(self):
        stock = self.root / "stock.csv"
        stock.write_text("mock inventory\n")
        self.plan()
        self.prepare("--environment", "mock")
        self.product("C2", "--environment", "mock")
        self.product("C3")
        stock.unlink()
        self.prepare("--environment", "live", expected=1)
        block = self.prepare("--environment", "live", "--confirm-case", "C1")
        key = re.search(r"D-\d+", block).group()
        self.defect("diagnose", key, "--category", "試験データ", "--cause", "検証環境の在庫CSVが不足",
                    "--evidence", "run.log")
        self.defect("fix", key, "--change", "DATA-12 検証環境の在庫CSVを配布", "--version", "v2",
                    "--evidence", "run.log")
        stock.write_text("current inventory\n")
        for environment in ("mock", "live"):
            args = ("--reason", "DATA-12の配布を確認", "--environment", environment)
            self.prepare(*args, version="v2")
            output = self.product("C1", *args, version="v2")
            name = re.search(r"RUN-\d+", output).group()
            self.defect("resolve", key, "--retest", name, expected=int(environment == "mock"))
        report = self.gate("test-report")
        self.assertIn("| 初回 | 3 | 2 | 0 | 0 | 1 | 0 | 0 |", report)
        self.assertIn("| 最終 | 3 | 3 | 0 | 0 | 0 | 0 | 0 |", report)
        self.assertEqual(self.rows("不具合一覧")[0]["状態"], "解決")

    def test_manual_confirmations_keep_the_first_completed_anchor(self):
        self.plan()
        self.prepare(expected=1)
        row = self.rows("観測と再試験")[0]
        runs = [re.search(r"RUN-\d+", self.gate("test-begin", "--phase", trials.PHASE, "--case-id", case,
                                                "--version", "v1", "--blocked", "--operation", "準備の失敗を照合")).group()
                for case in ("C1", "C2")]
        self.gate("test-result", "--run-id", runs[1], "--outcome", "実施不能", "--actual", "共通データが使用不可",
                  "--evidence", "run.log", expected=1)
        for run in reversed(runs):
            reply = self.gate("test-result", "--run-id", run, "--outcome", "実施不能", "--actual",
                              row["実測・阻害理由"], "--evidence", row["保存証跡"])
            self.assertIn(runs[1].replace("RUN-", "D-"), reply)
        overview = self.rows("不具合一覧")
        self.assertEqual([r["不具合 ID"] for r in overview], [runs[1].replace("RUN-", "D-")])
        self.assertIn("stock.csv missing", row["実測・阻害理由"])

    def test_abandoned_command_requires_recovery_and_keeps_the_original_log(self):
        # The fixture exits its own disposable gate process after PREP has been committed.
        self.definition["command"] = [sys.executable, "-c", "import os, signal; os.kill(os.getppid(), signal.SIGTERM)"]
        self.plan()
        interrupted = self.prepare(expected=None)
        self.assertIn("PREP-000001", interrupted)
        self.assertIn("実行中", self.prepare(expected=1))
        self.product("C1", expected=1)
        evidence = self.records / "test-evidence/PREP-000001.in-progress.log"
        evidence_bytes = evidence.read_bytes()
        self.assertTrue(evidence_bytes)
        recovery = ("--interrupted", "PREP-000001", "--reason", "準備プロセスの中断を確認", "--evidence", evidence)
        self.prepare(*recovery, expected=1)
        self.prepare(*recovery, expected=1)
        self.assertEqual(evidence.read_bytes(), evidence_bytes)
        self.assertIn("実施不能", self.prepare("--confirm-case", "C1"))
        with closing(sqlite3.connect(self.records / "phase-gates.sqlite3")) as conn:
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM test_preparation_results").fetchone()[0], 1)
            with self.assertRaises(sqlite3.IntegrityError):
                conn.execute("DELETE FROM test_preparation_results")


if __name__ == "__main__":
    unittest.main()
