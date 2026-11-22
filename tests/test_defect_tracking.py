"""Exercise the phase defect ledgers from the public trial, defect and Excel CLIs."""

import hashlib
import json
import os
import re
import sqlite3
import subprocess
import sys
import unittest
from concurrent.futures import ThreadPoolExecutor
from xml.etree import ElementTree
from zipfile import ZipFile

import test_first_results as trials
from test_excel_books import workbook_contents


DEFECT = trials.GATE.with_name("defect_tracking.py")
EXPORT = trials.GATE.with_name("export_excel.py")
PHASE_NAMES = {"unit-testing": "単体試験", "integration-testing": "結合試験", "system-testing": "総合試験"}
LEGACY_COLUMNS = {
    "変更履歴": ("記録日時（UTC）", "不具合 ID", "変更内容"),
    "不具合一覧": ("不具合 ID", "作業 ID", "発見工程", "ケース ID", "ケース初回 RUN", "ケース初回日時（UTC）",
                   "発見 RUN", "発見日時（UTC）", "観測判定", "状態", "分類", "原因", "修正・変更参照先",
                   "修正版", "代表 ID", "処置を確認した RUN", "引継ぎ担当者", "次の対応"),
    "観測と再試験": ("不具合 ID", "工程", "ケース ID", "RUN", "区分", "記録日時（UTC）", "対象版・環境",
                     "対応仕様・対象・照合根拠", "前提", "手順", "期待結果", "実際の操作",
                     "実測・阻害理由", "判定", "理由・条件差分", "保存証跡"),
    "処置履歴": ("不具合 ID", "処置日時（UTC）", "処置", "分類・原因", "処置・根拠", "修正版", "代表 ID",
                 "承認者", "残存影響・適用範囲", "確認 RUN", "保存証跡", "引継ぎ担当者", "次の対応"),
}


def legacy_report(records=None, *, blank_rows=False):
    lines = ["# 不具合管理表", "", "## 文書情報", "", "| 項目 | 内容 |", "| --- | --- |",
             "| 正本 | .compass/records/phase-gates.sqlite3 の試験履歴・処置履歴 |",
             "| 証跡 | .compass/records/test-evidence/ |"]
    for section, columns in LEGACY_COLUMNS.items():
        lines.extend(["", f"## {section}", "", "| " + " | ".join(columns) + " |",
                      "| " + " | ".join(["---"] * len(columns)) + " |"])
        for row in (records or {}).get(section, [{}] if blank_rows else []):
            lines.append("| " + " | ".join(row.get(column, "") for column in columns) + " |")
    return "\n".join(lines) + "\n"


class DefectTrackingTests(unittest.TestCase):
    def setUp(self):
        self.trials = trials.FirstResultTests()
        self.trials.setUp()
        self.addCleanup(self.trials.doCleanups)
        self.root = self.trials.root
        self.records = self.root / ".compass/records"
        self.ledger = self.records / "integration-testing-defect-log.md"
        self.evidence = self.root / "review.log"
        self.evidence.write_text("Reviewed code diff and approved findings.", encoding="utf-8")

    def cli(self, script, *arguments, expected=0):
        result = subprocess.run(
            ["uv", "run", str(script), *map(str, arguments)], cwd=self.root,
            env={**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1"},
            capture_output=True, timeout=45, encoding="utf-8",
        )
        output = result.stdout + result.stderr
        self.assertEqual(result.returncode, expected, output)
        return output

    def defect(self, action, key, *arguments, expected=0):
        return self.cli(DEFECT, action, "--work-id", "W", "--id", key, *arguments, expected=expected)

    def ledger_text(self, phase=trials.PHASE):
        ledger = self.records / f"{phase}-defect-log.md"
        self.assertTrue(ledger.is_file(), f"試験の記録時に {ledger.name} を生成する")
        return ledger.read_text(encoding="utf-8")

    def start(self):
        self.trials.start()
        self.trials.plan()

    def diagnose(self, key):
        return self.defect("diagnose", key, "--category", "試験手順・期待結果",
                           "--cause", "取消条件を期待値に反映していなかった", "--evidence", self.evidence)

    def fix(self, key, expected=0):
        return self.defect("fix", key, "--change", "CASE-SPEC-17 の期待値を更新",
                           "--version", "v2", "--evidence", self.evidence, expected=expected)

    def handoff(self, key):
        return self.defect("handoff", key, "--owner", "予約担当の佐藤", "--next", "総合試験で実際の取消通知を照合",
                           "--reason", "通知処理の確認には次工程の環境が必要", "--evidence", self.evidence)

    def retest(self, case, phase=trials.PHASE):
        run = self.trials.begin(case, phase=phase, version="v2", extra=("--reason", "CASE-SPEC-17を反映"))
        actual = trials.stock_observations() if phase == "system-testing" else "更新された期待値と一致"
        if phase == "system-testing":
            (self.root / "run.log").write_text(actual, encoding="utf-8")
        self.trials.result(run, actual=actual)
        return run

    def test_manual_results_and_command_failures_are_immediately_traceable(self):
        self.start()
        first = self.trials.begin("C1")
        reply = self.trials.result(first, "不合格", "期待0、実測1")[1]
        key = first.replace("RUN-", "D-")
        self.assertIn(key, reply)
        text = self.ledger_text()
        for value in (key, "C1", first, trials.PHASE, "数量0を保存", "期待0、実測1", "手順A",
                      "v1", "不合格", "未分類", ".compass/records/test-evidence/"):
            self.assertIn(value, text)
        self.assertRegex(text, r"\| \d{4}/\d\d/\d\d \d\d:\d\d \|")
        observation = trials.table_records(trials.sections(text)["観測と再試験"])[0]
        self.assertEqual([observation.get(h) for h in ("前提", "手順", "期待結果")],
                         [trials.PRECONDITIONS, trials.STEPS, trials.EXPECTED])
        self.assertIn("対象ID照合", observation["対応仕様・対象・照合根拠"])
        self.trials.call("test-run", "--phase", trials.PHASE, "--case-id", "C2", "--version", "v1",
                         "--", sys.executable, "-c", "raise SystemExit(2)", expected=1)
        self.assertIn("終了コード 2", self.ledger_text())
        self.assertIn("判定不能", self.ledger_text())
        self.assertNotIn("製品実装", self.ledger_text())
        self.assertFalse((self.ledger.parent / "issue-log.md").exists())

    def test_fix_waits_for_whole_sweep_and_resolution_requires_verified_matching_retest(self):
        self.start()
        first = self.trials.begin("C1")
        self.trials.result(first, "不合格", "取消後の件数が1")
        key = first.replace("RUN-", "D-")
        self.diagnose(key)
        self.assertIn("初回一巡", self.fix(key, expected=1))
        other = self.trials.begin("C2")
        self.trials.result(other)
        self.fix(key)
        for wrong in (first, other, "RUN-999999"):
            self.defect("resolve", key, "--retest", wrong, expected=1)
        bad_version = self.trials.begin("C1", version="v1", extra=("--reason", "旧版で比較"))
        self.trials.result(bad_version)
        self.defect("resolve", key, "--retest", bad_version, expected=1)
        last = self.retest("C1")
        self.defect("resolve", key, "--retest", last)
        before = self.ledger_text()
        self.defect("resolve", key, "--retest", last)
        self.assertEqual(self.ledger_text(), before)
        for value in ("試験手順・期待結果", "取消条件を期待値に反映していなかった", "CASE-SPEC-17", "v2",
                      "解決", first, "再試験", last, "合格", "取消後の件数が1"):
            self.assertIn(value, before)
        self.assertIn(f"| C1 | {first} | 不合格 | {last} | 合格 |", self.trials.report())

    def test_defect_excel_keeps_the_literal_input_of_its_numbered_step(self):
        doc = self.trials.doc
        doc.write_text(doc.read_text(encoding="utf-8").replace(
            "数量0を登録する", "区分 `2. A\\|B<br>C & <x>` を登録する"), encoding="utf-8")
        self.start()
        self.trials.result(self.trials.begin("C1"), "不合格", "区分が登録できなかった")
        self.cli(EXPORT, self.ledger)
        with ZipFile(self.root / "books/結合試験不具合管理表.xlsx") as book:
            sheet = ElementTree.fromstring(book.read("xl/worksheets/sheet4.xml"))
            rows = [["".join(c.itertext()) for c in row.findall("{*}c")] for row in sheet.findall(".//{*}row")]
        headers = next(row for row in rows if "実測・阻害理由" in row)
        observed = next(row for row in rows if "区分が登録できなかった" in row)
        self.assertIn("区分 2. A|B<br>C & <x> を登録する", observed[headers.index("手順")])

    def test_shared_cause_requires_retest_of_each_affected_phase_and_case(self):
        scope = trials.PHASE + ",system-testing"
        self.trials.start(scope=scope)
        self.trials.plan(self.trials.doc, self.trials.document("system-testing", ["S1"]))
        a = self.trials.begin("C1")
        self.trials.result(a, "不合格", "APIで取消できない")
        self.trials.result(self.trials.begin("C2"))
        b = self.trials.begin("S1", "system-testing", extra=("--blocked",))
        self.trials.result(b, "実施不能", "API取消が成立せず、利用者シナリオに進めない")
        primary, duplicate = [run.replace("RUN-", "D-") for run in (a, b)]
        self.defect("duplicate", duplicate, "--target", primary, "--reason", "両工程の取消条件に同じ原因",
                    "--evidence", self.evidence)
        self.defect("duplicate", primary, "--target", duplicate, "--reason", "逆参照",
                    "--evidence", self.evidence, expected=1)
        self.diagnose(primary)
        self.fix(primary)
        retry_a = self.retest("C1")
        self.defect("resolve", primary, "--retest", retry_a, expected=1)
        self.trials.document(trials.PHASE, ["C1", "C2"], trials.sections(self.trials.report()), retry_a)
        self.assertIn(primary, self.trials.finish(expected=1)[1])
        self.handoff(primary)
        self.trials.finish()
        self.trials.start(phase="system-testing", scope=scope)
        retry_b = self.retest("S1", phase="system-testing")
        self.defect("resolve", primary, "--retest", retry_a, "--retest", retry_b)
        integration = trials.sections(self.ledger_text())
        system = trials.sections(self.ledger_text("system-testing"))
        for section in ("変更履歴", "不具合一覧", "観測と再試験", "処置履歴"):
            self.assertEqual({r["不具合 ID"] for r in trials.table_records(integration[section])}, {primary})
            self.assertEqual({r["不具合 ID"] for r in trials.table_records(system[section])}, {duplicate})
        resolved, = trials.table_records(integration["不具合一覧"])
        self.assertEqual((resolved["状態"], resolved["処置を確認した RUN"]), ("解決", f"{retry_a}、{retry_b}"))
        related, = trials.table_records(system["不具合一覧"])
        self.assertEqual((related["状態"], related["代表 ID"]), ("重複", primary))
        self.assertIn("実施不能", system["観測と再試験"])
        self.assertIn("利用者シナリオに進めない", system["観測と再試験"])
        # Reconfirm integration using the resolution, while system testing is still active.
        self.trials.finish()
        self.trials.start(phase="system-testing", scope=scope)
        self.trials.call("test-rejudge", "--run-id", retry_b, "--outcome", "不合格", "--version", "v2",
                         "--reason", "当初の通知ログに送信失敗を確認")
        self.assertIn("解決根拠を再確認", self.ledger_text())
        self.assertIn(retry_b.replace("RUN-", "D-"), self.ledger_text("system-testing"))
        self.assertIn(trials.PHASE + " 保留", self.trials.call("status")[1])
        self.assertIn(primary, self.trials.call("start", "--phase", "system-testing", "--mode", "production",
                                               "--scope", scope, "--input-evidence", "spec.md", "--target-id", "T1",
                                               expected=1)[1])

    def test_same_evidence_rejudgment_and_accepted_exception_keep_original_outcomes(self):
        self.start()
        a, b = self.trials.begin("C1"), self.trials.begin("C2")
        self.trials.result(a, "不合格", "ログの行を取り違えた")
        self.trials.result(b, "不合格", "取消通知が2回届いた")
        key_a, key_b = [run.replace("RUN-", "D-") for run in (a, b)]
        self.defect("resolve", key_a, "--rejudge", a, expected=1)
        self.trials.call("test-rejudge", "--run-id", a, "--outcome", "合格", "--version", "v1",
                         "--reason", "元ログ2行目で数量0を確認")
        self.defect("resolve", key_a, "--rejudge", a)
        self.defect("accept", key_b, "--reason", "限定運用期間に管理者が重複通知を照合",
                    "--approver", "運用責任者", "--impact", "取消通知が重複", "--evidence", "missing", expected=1)
        self.defect("accept", key_b, "--reason", "限定運用", "--approver", "未承認",
                    "--impact", "取消通知が重複", "--evidence", self.evidence, expected=1)
        self.defect("accept", key_b, "--reason", "限定運用期間に管理者が重複通知を照合",
                    "--approver", "運用責任者", "--impact", "取消通知が重複", "--evidence", self.evidence)
        text = self.ledger_text()
        for value in ("再判定で解消", "例外受容", "運用責任者", "取消通知が重複", "元ログ2行目", "ログの行を取り違えた"):
            self.assertIn(value, text)
        self.assertIn(f"| C1 | {a} | 不合格 | {a} | 合格 | 再判定 |", self.trials.report())
        self.assertIn(f"| C2 | {b} | 不合格 | {b} | 不合格 |", self.trials.report())

    def test_phase_gate_detects_missing_projection_and_report_rebuilds_it_for_excel(self):
        self.start()
        self.trials.result(self.trials.begin("C1"), "不合格", "1件残った")
        self.trials.result(self.trials.begin("C2"))
        last = self.retest("C1")
        before = self.ledger_text()
        self.trials.document(trials.PHASE, ["C1", "C2"], trials.sections(self.trials.report()), last)
        unrelated = self.records / "unit-testing-defect-log.md"
        unrelated.write_text("単体試験の作業中の表", encoding="utf-8")
        self.ledger.write_text("# 不具合管理表\n\n不合格なし", encoding="utf-8")
        self.assertIn("不具合管理表", self.trials.finish(expected=1)[1])
        self.ledger.unlink()
        self.cli(DEFECT, "report", "--phase", trials.PHASE)
        self.assertEqual(self.ledger_text(), before)
        self.assertIn("引継ぎ", self.trials.finish(expected=1)[1])
        self.defect("handoff", "D-000001", "--owner", "未定", "--next", "通知を照合", "--reason", "残存影響",
                    "--evidence", self.evidence, expected=1)
        self.handoff("D-000001")
        for value in ("未解決・引継ぎ", "予約担当の佐藤", "総合試験で実際の取消通知を照合"):
            self.assertIn(value, self.ledger_text())
        self.trials.finish()
        self.assertEqual(unrelated.read_text(encoding="utf-8"), "単体試験の作業中の表")
        self.cli(EXPORT, self.ledger)
        names, content = workbook_contents(self.root / "books/結合試験不具合管理表.xlsx")
        self.assertEqual(names, ["タイトル", "変更履歴", "不具合一覧", "観測・再試験", "処置履歴"])
        self.assertIn("1件残った", content)
        self.assertIn(last, content)
        with ZipFile(self.root / "books/結合試験不具合管理表.xlsx") as book:
            sheet = ElementTree.fromstring(book.read("xl/worksheets/sheet4.xml"))
            rows = [["".join(cell.itertext()) for cell in row.findall("{*}c")] for row in sheet.findall(".//{*}row")]
        headings = next(row for row in rows if "実測・阻害理由" in row)
        observed = dict(zip(headings, next(row for row in rows if "1件残った" in row)))
        self.assertEqual([observed.get(h) for h in ("前提", "手順", "期待結果")],
                         [v.replace("<br>", "\n") for v in (trials.PRECONDITIONS, trials.STEPS, trials.EXPECTED)])
        old_section = ("## 欠陥・処置（補足）\n\n"
                       "| ケース・実行 ID | 期待結果との差異 | 影響・再現条件 | 処置・再試験方針 | 課題 ID・証跡（該当時） |\n"
                       "| --- | --- | --- | --- | --- |\n"
                       "| C1 / RUN-000001 | 1件残った | 取消時 | 保存処理を修正し再試験 | run.log |\n\n")
        old_doc = re.sub(r"## 欠陥・処置（補足）\n.*?(?=## |\Z)", old_section,
                         self.trials.doc.read_text(encoding="utf-8"), flags=re.DOTALL)
        self.trials.doc.write_text(old_doc, encoding="utf-8")
        self.cli(trials.GATE.with_name("check_document.py"), trials.PHASE, self.trials.doc, "--mode", "production")

    def test_parallel_results_preserve_both_observations_and_rejudge_can_discover_defect(self):
        self.start()
        a, b = self.trials.begin("C1"), self.trials.begin("C2")
        with ThreadPoolExecutor(2) as pool:
            list(pool.map(lambda run: self.trials.result(run, "不合格", f"{run}で不一致"), [a, b]))
        for run in (a, b):
            self.assertIn(run.replace("RUN-", "D-"), self.ledger_text())
        last = self.retest("C1")
        self.trials.call("test-rejudge", "--run-id", last, "--outcome", "不合格", "--version", "v2",
                         "--reason", "保存した同じログに件数の差異がある")
        self.assertIn(last.replace("RUN-", "D-"), self.ledger_text())
        self.assertIn("保存した同じログに件数の差異", self.ledger_text())

    def test_projection_write_failure_recovers_the_committed_run_with_its_original_id(self):
        self.start()
        first = self.trials.begin("C1")
        self.ledger.mkdir()
        unrelated = self.records / "unit-testing-defect-log.md"
        unrelated.mkdir()
        failed = self.trials.result(first, "不合格", "取消数が1件", expected=1)[1]
        self.assertIn(self.ledger.name, failed)
        self.ledger.rmdir()
        self.cli(DEFECT, "report", "--phase", trials.PHASE)
        sections = trials.sections(self.ledger_text())
        observation, = trials.table_records(sections["観測と再試験"])
        self.assertEqual((observation["不具合 ID"], observation["RUN"], observation["実測・阻害理由"]),
                         ("D-000001", first, "取消数が1件"))
        self.assertTrue(unrelated.is_dir())

    def test_withdrawn_confirmation_reopens_the_question_and_gate_checks_its_evidence(self):
        self.start()
        first = self.trials.begin("C1")
        self.trials.result(first, "不合格", "期待した取消がない")
        self.trials.result(self.trials.begin("C2"))
        key = first.replace("RUN-", "D-")
        self.diagnose(key)
        self.fix(key)
        retry = self.retest("C1")
        self.defect("resolve", key, "--retest", retry)
        self.trials.call("test-rejudge", "--run-id", retry, "--outcome", "不合格", "--version", "v2",
                         "--reason", "当時のログに未取消を発見")
        self.assertIn("解決根拠を再確認", self.ledger_text())
        self.defect("resolve", key, "--retest", retry, expected=1)
        self.trials.document(trials.PHASE, ["C1", "C2"], trials.sections(self.trials.report()), retry)
        self.assertIn("解決根拠を再確認", self.trials.finish(expected=1)[1])
        self.defect("reopen", key, "--reason", "再判定の証跡を調査", "--evidence", self.evidence)
        self.assertIn("再調査", self.ledger_text())

    def test_empty_project_can_report_one_or_three_ledgers_without_creating_trial_history(self):
        self.cli(DEFECT, "report", expected=1)
        self.assertFalse(self.ledger.exists())
        readme = self.root / ".compass/README.md"
        readme.parent.mkdir(exist_ok=True)
        readme.write_text("# Compass", encoding="utf-8")
        self.cli(DEFECT, "report", "--phase", "system-testing")
        self.assertTrue(self.ledger_text("system-testing").startswith("# 総合試験不具合管理表\n"))
        self.assertFalse(self.ledger.exists())
        self.cli(DEFECT, "report")
        for phase, title in PHASE_NAMES.items():
            self.assertTrue(self.ledger_text(phase).startswith(f"# {title}不具合管理表\n"))
            self.assertEqual(trials.table_records(trials.sections(self.ledger_text(phase))["不具合一覧"]), [])
        self.assertFalse((self.ledger.parent / "phase-gates.sqlite3").exists())
        self.assertFalse((self.records / "defect-log.md").exists())

    def test_mixed_history_rebuilds_three_isolated_reports_with_stable_ids_and_preserves_legacy_files(self):
        for number, phase in enumerate(PHASE_NAMES, 1):
            work = "W-" + phase
            doc = self.trials.document(phase, ["SAME-ID"])
            self.trials.call("start", "--phase", phase, "--scope", phase, "--mode", "production",
                             "--target-id", "T1", "--input-evidence", "spec.md", "--no-external", work=work)
            self.trials.call("test-plan", "--version", "v1", "--document", doc.name, work=work)
            result = self.trials.call("test-run", "--phase", phase, "--case-id", "SAME-ID", "--version",
                                      "v1", "--", sys.executable, "-c", "raise SystemExit(1)",
                                      expected=1, work=work)[1]
            self.assertIn("不合格", result)
            self.assertIn(f"{phase}-defect-log.md", result)
            key = f"D-{number:06d}"
            self.cli(DEFECT, "diagnose", "--work-id", work, "--id", key, "--category", "環境・依存先",
                     "--cause", "接続先が異なる", "--evidence", self.evidence)
            sections = trials.sections(self.ledger_text(phase))
            self.assertIn(f"| {key} | {work} | {phase} | SAME-ID | RUN-{number:06d} |", sections["不具合一覧"])
            for section in ("変更履歴", "不具合一覧", "観測と再試験", "処置履歴"):
                self.assertEqual({r["不具合 ID"] for r in trials.table_records(sections[section])}, {key})
        self.defect("diagnose", "D-000001", "--category", "環境・依存先", "--cause", "接続先が異なる",
                    "--evidence", self.evidence, expected=1)
        before = {phase: self.ledger_text(phase) for phase in PHASE_NAMES}
        self.assertFalse((self.records / "defect-log.md").exists())
        legacy = self.records / "defect-log.md"
        old = legacy_report({"不具合一覧": [
            {"不具合 ID": f"D-{number:06d}", "作業 ID": f"W-{phase}", "発見工程": phase, "ケース ID": "SAME-ID",
             "発見 RUN": f"RUN-{number:06d}"} for number, phase in enumerate(PHASE_NAMES, 1)
        ]}) + "\n担当者の追記。D-999999 はこの案件の観測対象外。"
        legacy.write_text(old, encoding="utf-8")
        legacy_book = self.root / "books/不具合管理表.xlsx"
        legacy_book.parent.mkdir()
        legacy_book.write_bytes(b"user-edited legacy workbook")
        for phase in PHASE_NAMES:
            (self.records / f"{phase}-defect-log.md").unlink()
        report = self.cli(DEFECT, "report")
        files = [self.records / f"{phase}-defect-log.md" for phase in PHASE_NAMES]
        mtimes = [path.stat().st_mtime_ns for path in files]
        self.cli(DEFECT, "report")
        self.assertEqual([path.stat().st_mtime_ns for path in files], mtimes)
        for phase in PHASE_NAMES:
            self.assertIn(f"{phase}-defect-log.md", report)
            self.assertEqual(self.ledger_text(phase), before[phase])
        self.assertEqual(legacy.read_text(encoding="utf-8"), old)
        self.assertEqual(legacy_book.read_bytes(), b"user-edited legacy workbook")

    def test_empty_legacy_report_and_unfilled_template_generate_all_three_without_a_database(self):
        self.records.mkdir(parents=True)
        (self.records.parent / "README.md").write_text("# Compass", encoding="utf-8")
        legacy = self.records / "defect-log.md"
        for blank_rows in (False, True):
            with self.subTest(blank_rows=blank_rows):
                empty = legacy_report(blank_rows=blank_rows)
                legacy.write_text(empty, encoding="utf-8-sig")
                self.cli(DEFECT, "report")
                for phase in PHASE_NAMES:
                    sections = trials.sections(self.ledger_text(phase))
                    for section in LEGACY_COLUMNS:
                        self.assertEqual(trials.table_records(sections[section]), [])
                    (self.records / f"{phase}-defect-log.md").unlink()
                self.assertFalse((self.records / "phase-gates.sqlite3").exists())
                self.assertEqual(legacy.read_text(encoding="utf-8-sig"), empty)

    def test_partial_database_identifies_unrecoverable_legacy_defects_and_run_references(self):
        self.start()
        self.trials.result(self.trials.begin("C1"), "不合格", "現存する結果")
        self.ledger.unlink()
        legacy = self.records / "defect-log.md"
        for section, missing, field, value in [
            ("不具合一覧", "D-000042", "不具合 ID", "D-000042"),
            ("観測と再試験", "RUN-000042", "RUN", "RUN-000042"),
            ("処置履歴", "RUN-000043", "確認 RUN", "RUN-000001、RUN-000043"),
            ("変更履歴", "RUN-000044", "変更内容", "再試験 RUN-000044 合格"),
            ("不具合一覧", "別の案件", "作業 ID", "別の案件"),
        ]:
            with self.subTest(section=section, field=field):
                old = legacy_report({section: [{"不具合 ID": "D-000001", field: value}]})
                legacy.write_text(old, encoding="utf-8")
                report = self.cli(DEFECT, "report", expected=1)
                self.assertIn("手動", report)
                self.assertIn(missing, report)
                self.assertEqual(legacy.read_text(encoding="utf-8"), old)
                self.assertFalse(list(self.records.glob("*-testing-defect-log.md")))

    def test_legacy_observations_without_trial_history_require_recovery_before_creating_empty_ledgers(self):
        self.records.mkdir(parents=True)
        (self.records.parent / "README.md").write_text("# Compass", encoding="utf-8")
        legacy = self.records / "defect-log.md"
        old = "# 不具合管理表\n\nD-000042 旧運用で確認した取消失敗"
        legacy.write_text(old, encoding="utf-8")
        for empty_db in (False, True):
            if empty_db:
                with sqlite3.connect(self.records / "phase-gates.sqlite3") as conn:
                    conn.execute("CREATE TABLE old_gates(id INTEGER)")
                conn.close()
            report = self.cli(DEFECT, "report", expected=1)
            self.assertIn("phase-gates.sqlite3", report)
            self.assertIn("手動", report)
            self.assertFalse(list(self.records.glob("*-testing-defect-log.md")))
            self.assertEqual(legacy.read_text(encoding="utf-8"), old)

    def test_passed_gate_rechecks_its_own_resolution_and_evidence_without_watching_other_work(self):
        self.start()
        first = self.trials.begin("C1")
        self.trials.result(first, "不合格", "取消件数1")
        self.trials.result(self.trials.begin("C2"))
        key = first.replace("RUN-", "D-")
        self.diagnose(key)
        self.fix(key)
        retry = self.retest("C1")
        self.defect("resolve", key, "--retest", retry)
        self.trials.document(trials.PHASE, ["C1", "C2"], trials.sections(self.trials.report()), retry)
        self.trials.finish()
        document = self.trials.document("unit-testing", ["OTHER"])
        self.trials.call("start", "--phase", "unit-testing", "--scope", "unit-testing", "--mode", "production",
                         "--target-id", "T1", "--input-evidence", "spec.md", work="other")
        self.trials.call("test-plan", "--version", "v1", "--document", document.name, work="other")
        self.trials.call("test-run", "--phase", "unit-testing", "--case-id", "OTHER", "--version", "v1",
                         "--", sys.executable, "-c", "raise SystemExit(1)", expected=1, work="other")
        self.assertIn(trials.PHASE + " 通過", self.trials.call("status")[1])
        backup = self.evidence.read_bytes()
        proof = self.ledger.parent / "test-evidence" / (hashlib.sha256(backup).hexdigest() + ".log")
        proof.write_bytes(b"replaced evidence")
        self.assertIn(trials.PHASE + " 保留", self.trials.call("status")[1])
        proof.write_bytes(backup)
        self.assertIn(trials.PHASE + " 通過", self.trials.call("status")[1])
        self.defect("reopen", key, "--reason", "元の修正の適用範囲を再調査", "--evidence", self.evidence)
        status = self.trials.call("status")[1]
        self.assertIn(trials.PHASE + " 保留", status)
        self.assertIn(key, status)

    def test_historical_failures_remain_reportable_without_postdating_a_disposition(self):
        self.trials.start()
        doc = self.trials.document(trials.PHASE, ["C1"], {"試験ケース（必須）": trials.legacy_case_table()})
        db = self.ledger.parent / "phase-gates.sqlite3"
        saved_plan = {"batch": [trials.PHASE], "version": "v1", "baseline": {"build.txt": hashlib.sha256(b"v1").hexdigest()},
                      "cases": {"C1": {"document": doc.name, "fields": dict(zip(trials.LEGACY_HEADERS, trials.LEGACY_VALUES))}}}
        with sqlite3.connect(db) as conn:
            conn.execute("CREATE TABLE test_plans(work_id TEXT,phase TEXT,data TEXT NOT NULL,PRIMARY KEY(work_id,phase))")
            conn.execute("INSERT INTO test_plans VALUES (?,?,?)", ("W", trials.PHASE, json.dumps(saved_plan)))
        conn.close()
        self.trials.plan(doc)
        first = self.trials.begin("C1")
        log = self.root / "run.log"
        archived = {"at": "2025-05-03T15:04:05.123456+00:00", "outcome": "不合格", "reported": "不合格",
                    "actual": "当時の取消数1", "source": "run.log", "log": "run.log",
                    "hash": hashlib.sha256(log.read_bytes()).hexdigest(), "drift": "", "requires_rerun": False}
        with sqlite3.connect(db) as conn:
            conn.execute("INSERT INTO test_results VALUES (?,?)", (int(first[4:]), json.dumps(archived)))
            for seconds, outcome in (("12", "合格"), ("28", "不合格")):
                review = {"at": f"2025-05-03T15:04:{seconds}+00:00", "outcome": outcome, "reason": "当時のログで再確認"}
                conn.execute("INSERT INTO test_reviews(run,data) VALUES (?,?)", (int(first[4:]), json.dumps(review)))
        conn.close()
        self.trials.document(trials.PHASE, ["C1"])
        retry = self.retest("C1")
        self.trials.document(trials.PHASE, ["C1"], trials.sections(self.trials.report()), retry)
        self.ledger.unlink()
        self.trials.finish()
        self.cli(DEFECT, "report")
        text = self.ledger_text()
        self.assertIn("当時の取消数1", text)
        self.assertIn("未分類", text)
        self.assertNotIn("未解決・引継ぎ", text)
        sections = trials.sections(text)
        original = trials.table_records(sections["観測と再試験"])[0]
        self.assertEqual(original["記録日時"], "2025/05/04 00:04")
        self.assertEqual(trials.table_records(sections["不具合一覧"])[0]["発見日時"], "2025/05/04 00:04")
        revisions = [r["変更内容"] for r in trials.table_records(sections["変更履歴"])
                     if r["記録日時"] == "2025/05/04 00:04"]
        self.assertEqual(revisions, [f"発見 {first}", f"再判定（同一証跡） {first} 合格", f"再判定（同一証跡） {first} 不合格"])
        with sqlite3.connect(db) as conn:
            saved, = conn.execute("SELECT data FROM test_results WHERE run=?", (int(first[4:]),)).fetchone()
            self.assertEqual(json.loads(saved), archived)
        conn.close()
        self.assertIn("旧書式の原文", original["対応仕様・対象・照合根拠"])
        self.assertIn("old.csv", original["対応仕様・対象・照合根拠"])
        for field, expected in (("前提", "- 旧書式"), ("手順", "1. 旧書式の原文　旧取込を実行"),
                                ("期待結果", "- 旧書式の原文　数量を保存")):
            self.assertTrue(original[field].startswith(expected), original[field])


if __name__ == "__main__":
    unittest.main()
