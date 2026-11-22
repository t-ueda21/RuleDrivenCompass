"""Public CLI acceptance of the booking contract, trial journal and exported defect history."""

import difflib
import re
import shutil
import sys
import unittest
from itertools import chain
from string import Template
from xml.etree import ElementTree
from zipfile import ZipFile

import test_external_readiness as external
import test_first_results as trials
from test_decision_workflow import FIXTURES, InstalledBookingProject


PHASE = "integration-testing"
WORK = "booking-conflict"
CASE = "IT-01"
ASSETS = FIXTURES.parent / "booking_trial"
CONTENT = ("前提", "手順", "期待結果")


def workbook_table(path, sheet, column):
    with ZipFile(path) as book:
        sheets = ElementTree.fromstring(book.read("xl/workbook.xml")).findall(".//{*}sheet")
        number = next(i for i, page in enumerate(sheets, 1) if page.get("name") == sheet)
        data = ElementTree.fromstring(book.read(f"xl/worksheets/sheet{number}.xml"))
        rows = {
            int(row.get("r")): ["".join(cell.itertext()) for cell in row.findall("{*}c")]
            for row in data.findall(".//{*}row")
        }
    start, headers = next((i, cells) for i, cells in rows.items() if column in cells)
    records = []
    while (cells := rows.get(start + len(records) + 1)) and len(cells) == len(headers):
        records.append(dict(zip(headers, cells)))
    return records


class BookingContractTrialTests(InstalledBookingProject):
    def journal(self, command, *args, expected=0):
        return self.command("uv", "run", self.scripts / "check_phase_gate.py", command,
                            "--work-id", WORK, *args, expected=expected)

    def run_case(self, version, *options, expected=0):
        return self.journal("test-run", "--phase", PHASE, "--case-id", CASE, "--version", version,
                            *options, "--", "python", "check_duplicate.py", expected=expected)

    def test_booking_conflict_from_contract_to_both_workbooks(self):
        shutil.copytree(ASSETS / "src", self.root / "src")
        shutil.copy2(ASSETS / "check_duplicate.py", self.root)
        doc = self.root / "docs/integration-testing.md"
        template = (ASSETS / doc.name).read_text(encoding="utf-8")
        plan, results = template.split("<!-- 実行後に実測から以下を作成 -->")
        doc.write_text(plan, encoding="utf-8")
        endpoint = self.root / "src/booking.py"
        fixed = endpoint.read_text(encoding="utf-8")
        # Introduce the wrong mapping only in the temporary example application.
        self.assertEqual(fixed.count("HTTPStatus.CONFLICT"), 1)
        original = fixed.replace("HTTPStatus.CONFLICT", "HTTPStatus.INTERNAL_SERVER_ERROR")
        endpoint.write_text(original, encoding="utf-8")
        baseline = ["docs/detailed-design.md", "docs/database-design.md",
                    "src/booking.py", "src/store.py", "check_duplicate.py"]
        start = self.journal("start", "--phase", PHASE, "--mode", "production", "--scope", PHASE,
                             "--no-external", "--target-id", "IF-01", "--input-evidence", "docs/basic-design.md")
        self.assertIn("着手可", start)
        self.assertIn("IF-01", start)
        self.journal("test-plan", "--version", "booking-1.0", "--document", doc,
                     *chain.from_iterable(("--baseline", path) for path in baseline))

        discovered = self.run_case("booking-1.0", expected=1)
        defect = re.search(r"D-\d+", discovered).group()
        first_report = trials.sections(self.journal("test-report", "--phase", PHASE))
        first, = trials.table_records(first_report[trials.GENERATED[0]])
        self.assertIn("| 初回 | 1 | 0 | 1 | 0 | 0 | 0 | 0 |", first_report[trials.GENERATED[2]])
        self.check_measurement(first, 500, 1)
        self.assertEqual(first["判定"], "不合格")

        evidence = self.root / "diagnosis.txt"
        mapping = next(line.strip() for line in original.splitlines() if "HTTPStatus.INTERNAL_SERVER_ERROR" in line)
        evidence.write_text(
            "IF-01 は再送時に HTTP 409 を要求する。同じ備品・受取枠に順番に2回送信した。\n"
            + first["実際の結果"].replace("<br>", "\n") + "\n" + first["ログ・証跡の参照先"] + "\n" + mapping + "\n",
            encoding="utf-8",
        )
        cli = ("uv", "run", self.scripts / "defect_tracking.py")
        incident = ("--work-id", WORK, "--id", defect)
        self.command(*cli, "diagnose", *incident, "--category", "製品実装", "--cause",
                     "予約APIが既存予約との競合をHTTP 500へ対応付けていた。有効予約は1件のまま。", "--evidence", evidence)
        endpoint.write_text(fixed, encoding="utf-8")
        diff = self.root / "booking-conflict.diff"
        diff.write_text("".join(difflib.unified_diff(original.splitlines(True), fixed.splitlines(True),
                                                    "booking-1.0/src/booking.py", "booking-1.0.1/src/booking.py")),
                        encoding="utf-8")
        change = "src/booking.py で SlotAlreadyReserved をHTTP 409へ対応付けた。"
        self.command(*cli, "fix", *incident, "--change", change, "--version", "booking-1.0.1", "--evidence", diff)
        self.run_case("booking-1.0.1", "--reason", change)
        report = trials.sections(self.journal("test-report", "--phase", PHASE))
        saved, last = trials.table_records(report[trials.GENERATED[0]])
        self.assertEqual(saved, first)
        self.check_measurement(last, 409, 0)
        self.assertEqual(last["判定"], "合格")
        earlier, later = first["実行 ID"], last["実行 ID"]
        self.assertNotEqual(earlier, later)
        self.assertIn(f"| {CASE} | {earlier} | 不合格 | {later} | 合格 | 再試験 |", report[trials.GENERATED[1]])
        self.assertIn("| 最終 | 1 | 1 | 0 | 0 | 0 | 0 | 0 |", report[trials.GENERATED[2]])
        self.command(*cli, "resolve", *incident, "--retest", later)
        self.command(*cli, "report")

        tables = "\n\n".join(f"## {title}\n\n{report[title].strip()}" for title in trials.GENERATED)
        completed = Template(results).substitute(tables=tables, defect=defect, first=earlier, last=later,
                                                 first_actual=first["実際の結果"], last_actual=last["実際の結果"])
        doc.write_text(plan + completed, encoding="utf-8")
        completion = self.journal("finish", "--phase", PHASE, "--document", doc, "--evidence", diff,
                                  "--review", "confirmed")
        self.assertIn("通過", completion)
        self.assertIn(f"{PHASE} 通過", self.journal("status"))
        self.command("uv", "run", self.scripts / "export_excel.py", doc, ".compass/records/integration-testing-defect-log.md")
        self.check_workbooks(first, last, defect)

    def check_workbooks(self, first, last, defect):
        earlier, later = first["実行 ID"], last["実行 ID"]
        books = self.root / "books"
        integration, defects = books / "結合試験書.xlsx", books / "結合試験不具合管理表.xlsx"
        case, = workbook_table(integration, "試験ケース", "接続した要素・境界")
        self.assertTrue(all(s.startswith("- ") for k in ("前提", "期待結果") for s in case[k].splitlines()))
        self.assertEqual([len(case[k].splitlines()) for k in CONTENT], [2, 3, 3])
        steps = case["手順"].splitlines()
        self.assertEqual([s[:3] for s in steps], ["1. ", "2. ", "3. "])
        for step in steps[:2]:
            self.assertIn("備品ID 17・受取枠ID 3", step)
        executions = workbook_table(integration, "実行結果", "ログ・証跡の参照先")
        observations = workbook_table(defects, "観測・再試験", "実測・阻害理由")
        self.assertEqual([r["実行 ID"] for r in executions], [earlier, later])
        self.assertEqual([r["RUN"] for r in observations], [earlier, later])
        for row in [case, *executions, *observations]:
            self.assertFalse(any("入力" in name for name in row))
            self.assertEqual([row[key] for key in CONTENT], [case[key] for key in CONTENT])
        for trial, run, observation in zip((first, last), executions, observations):
            actual = trial["実際の結果"].replace("<br>", "\n")
            self.assertEqual(run["実際の結果"], actual)
            self.assertEqual(observation["実測・阻害理由"], actual)
            self.assertEqual(observation["保存証跡"], trial["ログ・証跡の参照先"])
            self.assertEqual(observation["不具合 ID"], defect)
        item, = workbook_table(defects, "不具合一覧", "観測判定")
        self.assertEqual([item[k] for k in ("不具合 ID", "発見 RUN", "状態", "分類", "修正版", "処置を確認した RUN")],
                         [defect, earlier, "解決", "製品実装", "booking-1.0.1", later])

    def check_measurement(self, trial, replay_status, exit_code):
        actual = trial["実際の結果"]
        for value in ("初回送信 HTTP 201（予約ID 1）", f"再送 HTTP {replay_status}", "有効予約1件（予約ID 1）",
                      f"終了コード {exit_code}"):
            self.assertIn(value, actual)
        log = (self.root / trial["ログ・証跡の参照先"]).read_text(encoding="utf-8")
        self.assertIn(f"POST /bookings equipment_id=17 slot_id=3: {replay_status}", log)
        self.assertIn("initial=[], before_replay=[(1, 17, 3)], after_replay=[(1, 17, 3)]", log)


class AutomaticObservationsTests(unittest.TestCase):
    def test_observation_text_cannot_become_external_connection_evidence(self):
        project = external.ExternalReadinessTests()
        project.setUp()
        self.addCleanup(project.doCleanups)
        project.review(project.resource())
        project.prepare()
        runner = project.root / "local_output.py"
        runner.write_text('''\
import json, os
run, case = os.environ['RDC_RUN_ID'], os.environ['RDC_CASE_ID']
sample = dict(run=run, case=case, resource='EXT-1', environment='live', observation='sample response 200')
print('RDC-OBSERVATION ' + json.dumps(dict(run=run, case=case, actual='RDC-EXTERNAL ' + json.dumps(sample))))
''', encoding="utf-8")
        output = project.cli("test-run", "--phase", PHASE, "--case-id", "C1", "--version", "v1",
                             "--environment", "live", "--", sys.executable, runner.name, expected=1)
        self.assertIn("判定不能", output)
        self.assertIn("RDC-EXTERNAL", output)

    def test_observations_belong_to_one_run_and_case_and_cannot_set_the_verdict(self):
        project = trials.FirstResultTests()
        project.setUp()
        self.addCleanup(project.doCleanups)
        cases = ["observed", "other-case", "other-run", "ambiguous"]
        doc = project.document(trials.PHASE, cases)
        project.start()
        project.plan(doc)
        runner = project.root / "observations.py"
        runner.write_text('''\
import json, os, sys
case = sys.argv[1]
run = os.environ['RDC_RUN_ID']
message = {'run': run, 'case': case, 'actual': 'HTTP 500　有効予約1件'}
if case == 'other-case':
    message['case'] = 'observed'
if case == 'other-run':
    message['run'] = 'RUN-999999'
print('RDC-OBSERVATION ' + json.dumps(message))
if case == 'ambiguous':
    print('RDC-OBSERVATION ' + json.dumps(dict(message, actual='HTTP 409')))
sys.exit(1)
''', encoding="utf-8")
        for case in cases:
            project.call("test-run", "--phase", trials.PHASE, "--case-id", case, "--version", "v1",
                         "--", sys.executable, runner.name, case, expected=1)
        report = trials.sections(project.report())["実行結果（必須）"]
        records = {row["ケース ID・項目名"]: row for row in trials.table_records(report)}
        for case in cases:
            with self.subTest(case=case):
                row = records[case]
                self.assertEqual(row["判定"], "不合格")
                self.assertIn("終了コード 1", row["実際の結果"])
                if case == "observed":
                    self.assertIn("HTTP 500　有効予約1件", row["実際の結果"])
                else:
                    self.assertEqual(row["実際の結果"], "終了コード 1")
