"""Regression checks for RDC's first-attempt policy through the public gate CLI."""

import hashlib
import json
import os
import re
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from xml.etree import ElementTree
from zipfile import ZipFile


ROOT = Path(__file__).resolve().parents[1]
FRAMEWORK = ROOT / "plugins/compass/skills/compass-setup/assets/compass"
GATE = FRAMEWORK / "documents/scripts/check_phase_gate.py"
PHASES = FRAMEWORK / "workflow/phase"
PHASE = "integration-testing"
GENERATED = ("実行結果（必須）", "初回・最終結果（必須）", "判定集計（必須）")
PRECONDITIONS = "- 在庫DBに接続済み<br>- 商品Aの在庫は0件"
STEPS = "1. 在庫画面を開く<br>2. 手順Aで fixtures/zero.csv の数量0を登録する"
EXPECTED = "- 数量0を保存<br>- 監査行を1件記録"
LEGACY_HEADERS = ["ケース ID・項目名", "基本設計の契約 ID・項目名", "接続した要素・境界",
                  "前提・データ・呼び出し条件", "試験手順・コードの参照先", "期待する応答・状態変化"]
LEGACY_VALUES = ["C1", "T1", "在庫", "在庫0、old.csv。準備と投入の区分は記録なし", "旧取込を実行", "数量を保存"]


def legacy_case_table():
    return "\n".join("| " + " | ".join(row) + " |" for row in (
        LEGACY_HEADERS, ["---"] * len(LEGACY_HEADERS), LEGACY_VALUES,
    ))


def sections(text):
    parts = re.split(r"^## (.+)$", text, flags=re.MULTILINE)
    return dict(zip(parts[1::2], parts[2::2]))


def stock_observations():
    with sqlite3.connect(":memory:") as db:
        db.executescript("CREATE TABLE stock(qty INTEGER); CREATE TABLE audit(qty INTEGER);"
                         "CREATE TRIGGER record_insert AFTER INSERT ON stock "
                         "BEGIN INSERT INTO audit VALUES (new.qty); END; INSERT INTO stock VALUES (0);")
        quantity, = db.execute("SELECT qty FROM stock").fetchone()
        count, = db.execute("SELECT count(*) FROM audit").fetchone()
    if (quantity, count) != (0, 1):
        raise AssertionError((quantity, count))
    return f"数量0を保存 → 在庫DBの数量{quantity}\n監査行を1件記録 → 監査表に{count}件"


def table_records(body):
    rows = [[v.strip() for v in line.strip("|").split("|")]
            for line in body.splitlines() if line.startswith("|")]
    return [dict(zip(rows[0], row, strict=True)) for row in rows[2:]]


class FirstResultTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        (self.root / "spec.md").write_text("# 受入条件\n\nT1: 0以上を受理する。", encoding="utf-8")
        (self.root / "build.txt").write_text("v1", encoding="utf-8")
        (self.root / "run.log").write_text("observed original facts", encoding="utf-8")
        self.doc = self.document(PHASE, ["C1", "C2"])

    def document(self, phase, cases, generated=None, final_run=None):
        doc = self.root / f"{phase}.md"
        template = (PHASES / phase / "references/template.md").read_text(encoding="utf-8")
        out = [template.splitlines()[0]]
        for title, body in sections(template).items():
            out.extend(["", "## " + title, ""])
            if generated and title in generated:
                out.append(generated[title].strip())
                continue
            if title.endswith("（補足）"):
                out.append("該当なし（独立した検証ケース）")
                continue
            rows = [line for line in body.splitlines() if line.startswith("|")]
            out.extend(rows[:2])
            cols = [v.strip() for v in rows[0].strip("|").split("|")]
            if title == "試験ケース（必須）":
                data = [[case, "T1", "在庫", PRECONDITIONS, STEPS, EXPECTED] for case in cases]
            elif phase == "system-testing" and title == "判定根拠（必須）":
                data = [["T1", "在庫", EXPECTED, "spec.md"]]
            elif title in ("試験範囲と完了判定（必須）", "対象範囲の判定（必須）"):
                data = [
                    ["T1", f"{cases[0]} / {final_run or 'RUN-OLD'}", "合格", "在庫DBを照合", "合格"]
                ]
            else:
                data = [
                    [v.strip() or "記録済みの試験値" for v in row.strip("|").split("|")]
                    for row in rows[2:]
                ]
            for row in data:
                self.assertEqual(len(row), len(cols))
                out.append("| " + " | ".join(row) + " |")
        doc.write_text("\n".join(out) + "\n", encoding="utf-8")
        return doc

    def call(self, *args, work="W", expected=0):
        if args[0] == "start":
            args = (*args, "--no-external")
        p = subprocess.run(
            ["uv", "run", str(GATE), args[0], "--work-id", work, *map(str, args[1:])],
            cwd=self.root,
            capture_output=True,
            encoding="utf-8",
            timeout=45,
            env={**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1"},
        )
        output = p.stdout + p.stderr
        if expected is not None:
            self.assertEqual(p.returncode, expected, output)
        return p.returncode, output

    def start(self, phase=PHASE, scope=PHASE):
        self.call(
            "start",
            "--phase",
            phase,
            "--scope",
            scope,
            "--mode",
            "production",
            "--target-id",
            "T1",
            "--input-evidence",
            "spec.md",
        )

    def plan(self, *docs, expected=0):
        args = ["test-plan", "--version", "v1", "--baseline", "build.txt"]
        for doc in docs or (self.doc,):
            args.extend(["--document", doc.name])
        return self.call(*args, expected=expected)

    def begin(self, case, phase=PHASE, version="v1", extra=(), expected=0):
        _, output = self.call(
            "test-begin",
            "--phase",
            phase,
            "--case-id",
            case,
            "--version",
            version,
            "--operation",
            "テスト呼出",
            *extra,
            expected=expected,
        )
        return re.search(r"RUN-\d+", output).group() if expected == 0 else output

    def result(self, run, verdict="合格", actual="数量0", expected=0):
        return self.call(
            "test-result",
            "--run-id",
            run,
            "--outcome",
            verdict,
            "--actual",
            actual,
            "--evidence",
            "run.log",
            expected=expected,
        )

    def finish(self, phase=PHASE, expected=0):
        return self.call(
            "finish",
            "--phase",
            phase,
            "--document",
            f"{phase}.md",
            "--evidence",
            "spec.md",
            "--review",
            "confirmed",
            expected=expected,
        )

    def defect(self, action, run, *options):
        result = subprocess.run(
            ["uv", "run", str(GATE.with_name("defect_tracking.py")), action, "--work-id", "W",
             "--id", run.replace("RUN-", "D-"), *options], cwd=self.root, capture_output=True,
            encoding="utf-8", timeout=45, env={**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1"},
        )
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def report(self, phase=PHASE):
        return self.call("test-report", "--phase", phase)[1]

    def check_document(self):
        return subprocess.run(
            ["uv", "run", str(GATE.with_name("check_document.py")), PHASE, self.doc.name],
            cwd=self.root, capture_output=True, encoding="utf-8",
            env={**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1"},
        )

    def test_failed_procedure_then_repair_after_sweep(self):
        self.start()
        self.plan()
        a = self.begin("C1")
        self.result(a, "判定不能", "CSV名の誤記で停止")
        self.result(a, "合格", expected=1)
        self.begin("C1", extra=("--reason", "手順を訂正"), expected=1)
        b = self.begin("C2")
        self.begin("C1", extra=("--reason", "手順を訂正"), expected=1)
        self.result(b)
        self.begin("C1", expected=1)
        self.doc.write_text(
            self.doc.read_text(encoding="utf-8").replace("手順A", "手順B", 1), encoding="utf-8"
        )
        retry = self.begin("C1", version="v2", extra=("--reason", "原因はCSV名の誤記。手順Bに修正"))
        (self.root / "run.log").write_text("second log", encoding="utf-8")
        self.result(retry)
        report = self.report()
        self.assertIn(f"| C1 | {a} | 判定不能 | {retry} | 合格 | 再試験 |", report)
        self.assertIn("CSV名の誤記で停止", report)
        self.assertIn("手順Bに修正", report)
        runs = {r["実行 ID"]: r for r in table_records(sections(report)[GENERATED[0]])}
        self.assertEqual(runs[a]["手順"], STEPS)
        self.assertEqual(runs[retry]["手順"], STEPS.replace("手順A", "手順B"))
        self.assertIn("| 初回 | 2 | 1 | 0 | 1 | 0 | 0 | 0 |", report)
        self.assertIn("| 最終 | 2 | 2 | 0 | 0 | 0 | 0 | 0 |", report)
        copies = list((self.root / ".compass/records/test-evidence").rglob("*"))
        self.assertIn(b"observed original facts", [p.read_bytes() for p in copies if p.is_file()])
        self.start()
        self.assertIn(f"| C1 | {a} | 判定不能 |", self.report())

    def test_updated_upstream_needs_a_new_trial_for_the_current_version(self):
        self.start()
        doc = self.document(PHASE, ["C1"])
        self.plan(doc)
        first = self.begin("C1")
        self.result(first)
        self.document(PHASE, ["C1"], sections(self.report()), first)
        self.finish()
        (self.root / "spec.md").write_text("T1: 数量0を保存した後に結果を通知する。\n", encoding="utf-8")
        self.start()
        failure = self.finish(expected=1)[1]
        self.assertIn("最終試行の対象資料", failure)
        last = self.begin("C1", extra=("--reason", "変更された対象資料で確認"))
        self.result(last)
        self.document(PHASE, ["C1"], sections(self.report()), last)
        self.finish()
        self.assertIn(f"| C1 | {first} | 合格 | {last} | 合格 |", self.report())

    def test_trial_after_compaction_records_actual_ledger_bytes_and_can_finish_against_its_original_input(self):
        name = ".compass/records/issue-log.md"
        path = self.root / name
        path.parent.mkdir(parents=True)
        path.write_text("## 課題一覧\n\n| 課題 ID | 状態 |\n| --- | --- |\n| Q-090 | 未照会 |\n", encoding="utf-8")
        self.call("start", "--phase", PHASE, "--scope", PHASE, "--mode", "production", "--target-id", "T1",
                  "--input-evidence", "spec.md", "--input-evidence", name)
        self.plan(self.document(PHASE, ["C1"]))
        subprocess.run([sys.executable, str(GATE.with_name("issue_log.py")), "compact", "--project", str(self.root)],
                       check=True, capture_output=True)
        run = self.begin("C1")
        self.result(run)
        with closing(sqlite3.connect(path.with_name("phase-gates.sqlite3"))) as conn:
            recorded = json.loads(conn.execute("SELECT data FROM test_attempts").fetchone()[0])
        self.assertEqual(recorded["baseline"][name], hashlib.sha256(path.read_bytes()).hexdigest())
        self.document(PHASE, ["C1"], sections(self.report()), run)
        self.assertIn("通過", self.finish()[1])

    def test_case_cannot_register_an_unverified_upstream_id(self):
        self.start()
        text = self.doc.read_text(encoding="utf-8")
        self.doc.write_text(text.replace("| C2 | T1 |", "| C2 | UNVERIFIED |"), encoding="utf-8")
        _, output = self.plan(self.doc, expected=1)
        self.assertIn("UNVERIFIED", output)

    def test_gate_rejects_erased_first_row_and_false_counts(self):
        self.start()
        self.plan()
        first = self.begin("C1")
        self.result(first, "不合格", "期待0、観測1")
        self.result(self.begin("C2"))
        self.defect("diagnose", first, "--category", "製品実装", "--cause", "在庫の初期値が1", "--evidence", "run.log")
        self.defect("fix", first, "--change", "在庫の初期値を0へ修正", "--version", "v1", "--evidence", "run.log")
        last = self.begin("C1", extra=("--reason", "初期値を修正"))
        self.result(last)
        self.defect("resolve", first, "--retest", last)
        tables = sections(self.report())
        self.document(PHASE, ["C1", "C2"], tables, last)
        self.finish()
        original = self.doc.read_text(encoding="utf-8")
        for tampered in (
            "\n".join(
                line for line in original.splitlines() if not line.startswith(f"| {first} |")
            ),
            original.replace(f"| C1 | {first} | 不合格 |", f"| C1 | {last} | 合格 |"),
            original.replace("| 初回 | 2 | 1 | 1 |", "| 初回 | 2 | 2 | 0 |"),
        ):
            self.assertNotEqual(original, tampered)
            self.doc.write_text(tampered, encoding="utf-8")
            self.finish(expected=1)

    def test_rejudgment_keeps_single_run_and_original_evidence(self):
        self.start()
        self.plan()
        first = self.begin("C1")
        self.result(first, "不合格", "ログには0、当初は異常と判定")
        args = [
            "test-rejudge",
            "--run-id",
            first,
            "--outcome",
            "合格",
            "--reason",
            "元の期待値0と同じログの0が一致",
            "--version",
        ]
        self.call(*args, "v1", expected=1)
        self.result(self.begin("C2"))
        self.call(*args, "v2", expected=1)
        self.call(*args, "v1")
        report = self.report()
        self.assertIn(f"| C1 | {first} | 不合格 | {first} | 合格 | 再判定 |", report)
        self.assertIn("元の期待値0と同じログの0が一致", report)
        self.assertEqual(len(re.findall(r"^\| RUN-\d+ \|", report, re.MULTILINE)), 2)
        self.doc.write_text(
            self.doc.read_text(encoding="utf-8").replace("数量0を保存", "数量1を保存", 1),
            encoding="utf-8",
        )
        self.call(*args, "v1", expected=1)

    def test_multiple_phases_share_sweep_and_blocked_is_not_a_pass(self):
        scope = PHASE + ",system-testing"
        self.start(scope=scope)
        second = self.document("system-testing", ["S1"])
        self.plan(self.doc, expected=1)
        self.plan(self.doc, second)
        a = self.begin("C1")
        self.result(a, "不合格", "登録0件")
        self.result(self.begin("C2"))
        self.begin("C1", extra=("--reason", "修正"), expected=1)
        self.begin("S1", "system-testing", expected=1)
        blocked = self.begin("S1", "system-testing", extra=("--blocked",))
        self.result(blocked, "合格", expected=1)
        self.result(blocked, "実施不能", "結合試験 C1 が不合格で前提未達")
        self.call(
            "test-rejudge",
            "--run-id",
            blocked,
            "--outcome",
            "合格",
            "--reason",
            "再読",
            "--version",
            "v1",
            expected=1,
        )
        self.result(self.begin("C1", extra=("--reason", "登録処理を修正")))
        self.assertIn(f"| S1 | {blocked} | 実施不能 |", self.report("system-testing"))

    def test_frozen_plan_cannot_shrink_or_change_before_sweep(self):
        self.start()
        self.plan()
        self.result(self.begin("C1"))
        self.document(PHASE, ["C1"])
        self.plan(expected=1)
        self.begin("C2", expected=1)
        self.document(PHASE, ["C1", "C2"])
        self.begin("C2", version="v2", expected=1)
        (self.root / "build.txt").write_text("changed", encoding="utf-8")
        self.begin("C2", expected=1)
        (self.root / "build.txt").write_text("v1", encoding="utf-8")
        self.result(self.begin("C2"))

    def test_unfinished_attempt_survives_restart_and_concurrent_begins(self):
        self.start()
        self.plan()
        args = [
            "test-begin",
            "--phase",
            PHASE,
            "--case-id",
            "C1",
            "--operation",
            "テスト呼出",
            "--version",
            "v1",
        ]
        with ThreadPoolExecutor(2) as pool:
            results = list(pool.map(lambda _: self.call(*args, expected=None), range(2)))
        self.assertEqual(sorted(code for code, _ in results), [0, 1])
        first = re.search(r"RUN-\d+", next(out for code, out in results if code == 0)).group()
        self.start()
        self.assertIn(f"| C1 | {first} | 実行中 |", self.report())
        self.begin("C1", expected=1)
        self.result(first, "判定不能", "実行中断をログで確認")
        self.finish(expected=1)

    def test_all_three_templates_and_all_pass_summary(self):
        for phase in ("unit-testing", PHASE, "system-testing"):
            with self.subTest(phase=phase):
                work = "W-" + phase
                doc = self.document(phase, ["ONLY"])
                self.call(
                    "start",
                    "--phase",
                    phase,
                    "--scope",
                    phase,
                    "--mode",
                    "production",
                    "--target-id",
                    "T1",
                    "--input-evidence",
                    "spec.md",
                    work=work,
                )
                self.call("test-plan", "--version", "v1", "--document", doc.name, work=work)
                out = self.call(
                    "test-begin",
                    "--phase",
                    phase,
                    "--case-id",
                    "ONLY",
                    "--version",
                    "v1",
                    "--operation",
                    "操作1",
                    work=work,
                )[1]
                run = re.search(r"RUN-\d+", out).group()
                actual = stock_observations() if phase == "system-testing" else "数量0"
                (self.root / "run.log").write_text(actual, encoding="utf-8")
                self.call(
                    "test-result",
                    "--run-id",
                    run,
                    "--outcome",
                    "合格",
                    "--actual",
                    actual,
                    "--evidence",
                    "run.log",
                    work=work,
                )
                text = self.call("test-report", "--phase", phase, work=work)[1]
                self.assertIn("| 初回 | 1 | 1 | 0 | 0 | 0 | 0 | 0 |", text)
                case = table_records(sections(doc.read_text(encoding="utf-8"))["試験ケース（必須）"])[0]
                attempt = table_records(sections(text)[GENERATED[0]])[0]
                for row in (case, attempt):
                    self.assertEqual([row.get(name) for name in ("前提", "手順", "期待結果")],
                                     [PRECONDITIONS, STEPS, EXPECTED])
                    self.assertFalse(any("入力" in header for header in row), row)
                    self.assertEqual([name for name, value in row.items() if "fixtures/zero.csv" in value], ["手順"])
                self.assertIn("T1", attempt["対応仕様・対象・照合根拠"])
                self.assertIn("在庫", attempt["対応仕様・対象・照合根拠"])
                self.assertIn("spec.md", attempt["対応仕様・対象・照合根拠"])
                self.assertEqual(attempt["実際の操作"], "操作1")
                doc = self.document(phase, ["ONLY"], sections(text), run)
                self.call(
                    "finish",
                    "--phase",
                    phase,
                    "--document",
                    doc.name,
                    "--evidence",
                    "run.log",
                    "--review",
                    "confirmed",
                    work=work,
                )

    def test_case_format_rejects_unstructured_lists_in_plan_document_and_finish(self):
        self.start()
        self.document(PHASE, ["C1"])
        valid = self.doc.read_text(encoding="utf-8")
        defects = [
            ("前提", PRECONDITIONS, "在庫DBに接続済み"),
            ("前提", PRECONDITIONS, "- 在庫DBに接続済み<br>- "),
            ("手順", STEPS, "- 在庫画面を開く"),
            ("手順", STEPS, "1. 在庫画面を開く<br>3. 数量0を登録する"),
            ("手順", STEPS, "2. 在庫画面を開く"),
            ("手順", STEPS, "1. 在庫画面を開く 2. 数量0を登録する"),
            ("期待結果", EXPECTED, "- 数量0を保存<br>監査行を1件記録"),
            ("期待結果", EXPECTED, "- TODO"),
        ]
        for field, old, new in defects:
            with self.subTest(field=field, new=new):
                self.doc.write_text(valid.replace(old, new, 1), encoding="utf-8")
                self.assertIn(field, self.plan(expected=1)[1])
        self.doc.write_text(valid, encoding="utf-8")
        self.plan()
        run = self.begin("C1")
        self.result(run)
        generated = sections(self.report())
        self.document(PHASE, ["C1"], generated, run)
        self.finish()
        for field, old, new in defects:
            with self.subTest(run=run, field=field, new=new):
                changed = {**generated, GENERATED[0]: generated[GENERATED[0]].replace(old, new, 1)}
                self.document(PHASE, ["C1"], changed, run)
                checked = self.check_document()
                self.assertEqual(checked.returncode, 1, checked.stdout + checked.stderr)
                self.assertIn(field, checked.stderr)
                self.assertIn(field, self.finish(expected=1)[1])

    def test_case_format_excel_has_line_breaks_in_case_and_run_cells(self):
        self.start()
        self.document(PHASE, ["C1"])
        case_title = "試験ケース（必須）"
        body = sections(self.doc.read_text(encoding="utf-8"))[case_title]
        literal = "区分 `2. A\\|B<br>C`"
        case = {case_title: body.replace(STEPS, STEPS.replace("数量0", literal))}
        self.document(PHASE, ["C1"], case)
        self.plan()
        run = self.begin("C1")
        self.result(run)
        self.document(PHASE, ["C1"], {**sections(self.report()), **case}, run)
        self.finish()
        (self.root / ".compass/README.md").write_text("# Compass\n", encoding="utf-8")
        exported = subprocess.run(
            ["uv", "run", str(GATE.with_name("export_excel.py")), self.doc.name, "-o", "試験票.xlsx"],
            cwd=self.root, capture_output=True, encoding="utf-8",
            env={**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1"},
        )
        self.assertEqual(exported.returncode, 0, exported.stdout + exported.stderr)
        rows = []
        with ZipFile(self.root / "books/試験票.xlsx") as book:
            for name in book.namelist():
                if name.startswith("xl/worksheets/") and name.endswith(".xml"):
                    for row in ElementTree.fromstring(book.read(name)).findall(".//{*}row"):
                        rows.append(["".join(cell.itertext()) for cell in row])
        expected_steps = STEPS.replace("<br>", "\n").replace("数量0", "区分 2. A|B<br>C")
        for key in ("C1", run):
            matching = [row for row in rows if row[0] == key and expected_steps in row]
            self.assertEqual(len(matching), 1, key)
            for field in (PRECONDITIONS, EXPECTED):
                self.assertIn(field.replace("<br>", "\n"), matching[0])

    def test_new_plan_and_its_retries_require_numbered_three_column_cases(self):
        self.start()
        self.document(PHASE, ["C1"], {"試験ケース（必須）": legacy_case_table()})
        error = self.plan(expected=1)[1]
        for term in ("前提", "手順", "期待結果", "入力", "移行"):
            self.assertIn(term, error)
        self.assertIn("初回記録なし", self.report())
        self.document(PHASE, ["C1"])
        self.plan()
        self.result(self.begin("C1"))
        self.document(PHASE, ["C1"], {"試験ケース（必須）": legacy_case_table()})
        for options in ((), ("--blocked",)):
            with self.subTest(options=options):
                error = self.begin("C1", version="v2", extra=("--reason", "仕様を再確認", *options), expected=1)
                self.assertIn("移行", error)
        self.assertEqual(len(table_records(sections(self.report())[GENERATED[0]])), 1)

    def test_blocked_retry_uses_current_case_or_stops_before_allocating_a_run(self):
        self.start()
        other = self.document(PHASE, ["C2"]).rename(self.root / "other-cases.md")
        self.document(PHASE, ["C1"])
        self.plan(self.doc, other)
        original = self.doc.read_text(encoding="utf-8")
        self.doc.unlink()
        other.unlink()
        first = self.begin("C1", extra=("--blocked",))
        self.result(first, "実施不能", "開始前に試験環境が停止")
        self.result(self.begin("C2", extra=("--blocked",)), "実施不能", "別環境も停止")
        revised = (original.replace("商品Aの在庫は0件", "商品Aの在庫は3件")
                   .replace("fixtures/zero.csv", "fixtures/revised.csv").replace("数量0を保存", "数量3を保存"))
        self.doc.write_text(revised, encoding="utf-8")
        options = ("--blocked", "--reason", "改訂した手順で試験環境を再確認")
        second = self.begin("C1", version="v2", extra=options)
        self.result(second, "実施不能", "接続先が保守中")
        runs = table_records(sections(self.report().split("# integration-testing  other-cases.md")[0])[GENERATED[0]])
        self.assertEqual([row["実行 ID"] for row in runs], [first, second])
        self.assertEqual(runs[0]["手順"], STEPS)
        self.assertEqual(runs[1]["手順"], STEPS.replace("fixtures/zero.csv", "fixtures/revised.csv"))
        self.assertEqual(runs[1]["前提"], PRECONDITIONS.replace("商品Aの在庫は0件", "商品Aの在庫は3件"))
        self.assertEqual(runs[1]["期待結果"], EXPECTED.replace("数量0を保存", "数量3を保存"))
        self.assertEqual(runs[1]["判定"], "実施不能")
        self.doc.unlink()
        error = self.begin("C1", version="v3", extra=options, expected=1)
        self.assertIn(self.doc.name, error)
        self.assertEqual(len(re.findall(r"^\| RUN-\d+ \|", self.report(), re.MULTILINE)), 3)

    def test_case_format_accepts_existing_plan_and_original_combined_run_only_for_old_trials(self):
        self.start()
        self.document(PHASE, ["C1"])
        old_case = legacy_case_table()
        case_section = "試験ケース（必須）"
        self.document(PHASE, ["C1"], {case_section: old_case})
        # Simulate an unfinished pre-upgrade attempt with its original case, timestamp and source snapshot.
        saved = {"batch": [PHASE], "version": "v1",
                 "baseline": {"build.txt": hashlib.sha256(b"v1").hexdigest()},
                 "cases": {"C1": {"document": self.doc.name, "fields": dict(zip(LEGACY_HEADERS, LEGACY_VALUES))}}}
        database = self.root / ".compass/records/phase-gates.sqlite3"
        with sqlite3.connect(database) as conn:
            conn.execute("CREATE TABLE IF NOT EXISTS test_plans(work_id TEXT, phase TEXT, data TEXT NOT NULL, "
                         "PRIMARY KEY(work_id, phase))")
            conn.execute("INSERT INTO test_plans VALUES (?,?,?)", ("W", PHASE, json.dumps(saved, ensure_ascii=False)))
            conn.execute("CREATE TABLE IF NOT EXISTS test_attempts(id INTEGER PRIMARY KEY, work_id TEXT, phase TEXT, "
                         "case_id TEXT, data TEXT NOT NULL)")
            gate = json.loads(conn.execute("SELECT value FROM phase_gates WHERE work_id='W' AND phase=?", (PHASE,)).fetchone()[0])
            original = {"at": "2025-05-01T09:00:00+00:00", "version": "v1", "operation": "旧取込を実行",
                        "reason": "", "blocked": False, "case": saved["cases"]["C1"], "command": None, "ordinal": 1,
                        "baseline": {**saved["baseline"], **gate["inputs"]}, "target_inputs": list(gate["inputs"]),
                        "target_check": gate["target_checks"]["T1"]}
            conn.execute("INSERT INTO test_attempts VALUES (1,'W',?,'C1',?)", (PHASE, json.dumps(original, ensure_ascii=False)))
        conn.close()
        self.plan()
        first = "RUN-000001"
        pending = self.report()
        self.assertIn("2025/05/01 18:00", pending)
        self.assertIn(f"| C1 | {first} | 実行中 |", pending)
        self.assertIn(first, self.begin("C1", expected=1))
        self.result(first)
        report = sections(self.report())
        run = table_records(report[GENERATED[0]])[0]
        self.assertTrue(all(name in run for name in ("前提", "手順", "期待結果")), run)
        self.assertIn("旧書式", " ".join(run.values()))
        for value in LEGACY_VALUES:
            self.assertIn(value, " ".join(run.values()))
        self.document(PHASE, ["C1"], {**report, case_section: old_case}, first)
        self.finish()
        # Verify the same pre-upgrade ten-column report can still be submitted byte for byte.
        merged = " ／ ".join(f"{header}={value}" for header, value in zip(LEGACY_HEADERS[1:], LEGACY_VALUES[1:]))
        merged += " ／ 対象ID照合=" + original["target_check"]
        old_columns = ["実行 ID", "ケース ID・項目名", "実施日時", "対象版・環境", "試行時の入力・手順・期待結果",
                       "実際の操作", "実際の結果", "判定", "ログ・証跡の参照先", "原因・修正・再判定（該当時）"]
        old_row = [merged if header == "試行時の入力・手順・期待結果" else run[header] for header in old_columns]
        old_row[old_columns.index("実施日時")] = original["at"]
        combined = "\n".join("| " + " | ".join(row) + " |" for row in (old_columns, ["---"] * 10, old_row))
        self.document(PHASE, ["C1"], {**report, case_section: old_case, GENERATED[0]: combined}, first)
        self.finish()
        self.doc.write_text(self.doc.read_text(encoding="utf-8").replace(merged, "省略"), encoding="utf-8")
        self.assertIn("試験台帳", self.finish(expected=1)[1])
        self.document(PHASE, ["C1"])
        self.start()
        last = self.begin("C1", extra=("--reason", "入力ファイルを含む手順を確定"))
        self.result(last)
        mixed = sections(self.report())
        records = table_records(mixed[GENERATED[0]])
        self.assertEqual(records[1]["手順"], STEPS)
        self.assertIn("old.csv", " ".join(records[0].values()))
        self.document(PHASE, ["C1"], mixed, last)
        self.finish()
        with sqlite3.connect(database) as conn:
            recent = json.loads(conn.execute("SELECT data FROM test_attempts WHERE id=2").fetchone()[0])
        conn.close()
        recent_merged = " ／ ".join(f"{k}={v}" for k, v in recent["case"]["fields"].items() if k != LEGACY_HEADERS[0])
        recent_merged += " ／ 対象ID照合=" + recent["target_check"]
        last_row = [recent_merged if h == "試行時の入力・手順・期待結果" else records[1][h] for h in old_columns]
        combined += "\n| " + " | ".join(last_row) + " |"
        self.document(PHASE, ["C1"], {**mixed, GENERATED[0]: combined}, last)
        checked = self.check_document()
        self.assertEqual(checked.returncode, 1, checked.stdout + checked.stderr)
        self.assertIn("実行結果", checked.stderr)
        self.assertIn("実行結果", self.finish(expected=1)[1])

    def test_old_ledger_stays_readable_without_inventing_a_first_result(self):
        path = self.root / ".compass/records/phase-gates.sqlite3"
        path.parent.mkdir(parents=True)
        with sqlite3.connect(path) as db:
            db.execute(
                "CREATE TABLE phase_gates(work_id TEXT,phase TEXT,value TEXT,PRIMARY KEY(work_id,phase))"
            )
            db.execute(
                "INSERT INTO phase_gates VALUES ('W',?,?)",
                (
                    PHASE,
                    '{"mode":"production","scope":["integration-testing"],"targets":["T1"],"inputs":{},"status":"通過"}',
                ),
            )
        db.close()
        text = self.call("status")[1]
        self.assertIn("通過", text)
        self.assertIn("初回記録なし", text)
        self.finish(expected=1)

    def test_command_reserves_id_and_captures_launch_failure_and_retry(self):
        self.start()
        self.plan()

        def execute(case, command, *options, expected=0):
            return self.call(
                "test-run",
                "--phase",
                PHASE,
                "--case-id",
                case,
                "--version",
                "v1",
                *options,
                "--",
                *command,
                expected=expected,
            )[1]

        failed = execute("C1", [str(self.root / "missing-runner")], expected=1)
        first = re.search(r"RUN-\d+", failed).group()
        self.assertIn("判定不能", failed)
        success = [sys.executable, "-c", "print('output from | actual test')"]
        execute("C1", success, "--reason", "呼出名を修正", expected=1)
        execute("C2", success)
        self.defect("diagnose", first, "--category", "環境・依存先", "--cause", "ランナー名の誤記", "--evidence", "run.log")
        self.defect("fix", first, "--change", "実在するランナーを指定", "--version", "v1", "--evidence", "run.log")
        last = re.search(r"RUN-\d+", execute("C1", success, "--reason", "呼出名を修正")).group()
        self.defect("resolve", first, "--retest", last)
        report = self.report()
        self.assertIn(f"| C1 | {first} | 判定不能 | {last} | 合格 | 再試験 |", report)
        logs = [
            p.read_bytes()
            for p in (self.root / ".compass/records/test-evidence").rglob("*")
            if p.is_file()
        ]
        self.assertTrue(any(b"missing-runner" in log for log in logs))
        self.assertTrue(any(b"output from | actual test" in log for log in logs))
        self.document(PHASE, ["C1", "C2"], sections(report), last)
        self.finish()
        self.begin("C1", extra=("--blocked", "--reason", "状態確認"), expected=1)

    def test_mid_run_change_preserves_observation_and_requires_a_new_run(self):
        self.start()
        self.plan()
        first = self.begin("C1")
        (self.root / "build.txt").write_text("edited before recording", encoding="utf-8")
        self.result(first, "合格", "観測値は0")
        report = self.report()
        self.assertIn(f"| C1 | {first} | 判定不能 |", report)
        self.assertIn("観測値は0", report)
        self.assertIn("合格", sections(report)["実行結果（必須）"])
        self.result(self.begin("C2", extra=("--blocked",)), "実施不能", "初回版の再現ができない")
        (self.root / "build.txt").write_text("v1", encoding="utf-8")
        self.call(
            "test-rejudge",
            "--run-id",
            first,
            "--version",
            "v1",
            "--outcome",
            "合格",
            "--reason",
            "観測値0",
            expected=1,
        )

    def test_work_report_totals_include_all_planned_phases(self):
        self.start(scope=PHASE + ",system-testing")
        self.plan(self.doc, self.document("system-testing", ["C1"]))
        self.result(self.begin("C1"))
        text = self.call("test-report")[1]
        self.assertIn("作業全体", text)
        self.assertIn("初回 計画数 3 合格 1 不合格 0 判定不能 0 実施不能 0 未着手 2 実行中 0", text)

    def test_reopened_legacy_completed_phase_cannot_relabel_retest_as_first(self):
        path = self.root / ".compass/records/phase-gates.sqlite3"
        path.parent.mkdir(parents=True)
        with sqlite3.connect(path) as db:
            db.execute(
                "CREATE TABLE phase_gates(work_id TEXT,phase TEXT,value TEXT,PRIMARY KEY(work_id,phase))"
            )
            db.execute(
                "INSERT INTO phase_gates VALUES ('W',?,?)",
                (
                    PHASE,
                    '{"mode":"production","scope":["integration-testing"],"targets":["T1"],"inputs":{},"status":"通過"}',
                ),
            )
        db.close()
        self.start()
        self.plan(expected=1)
        self.assertIn("初回記録なし", self.call("status")[1])

    def test_command_that_never_started_cannot_be_rejudged_as_passed(self):
        self.start()
        self.plan()
        _, output = self.call(
            "test-run",
            "--phase",
            PHASE,
            "--case-id",
            "C1",
            "--version",
            "v1",
            "--",
            str(self.root / "missing-executable"),
            expected=1,
        )
        failed = re.search(r"RUN-\d+", output).group()
        self.result(self.begin("C2"))
        self.call(
            "test-rejudge",
            "--run-id",
            failed,
            "--version",
            "v1",
            "--outcome",
            "合格",
            "--reason",
            "実行を確認したつもり",
            expected=1,
        )
        self.assertIn(f"| C1 | {failed} | 判定不能 | {failed} | 判定不能 | 初回 |", self.report())

    def test_downstream_start_can_recover_from_target_outside_plan(self):
        scope = PHASE + ",system-testing"
        self.start(scope=scope)
        self.plan(self.doc, self.document("system-testing", ["S1"]))
        last = self.begin("C1")
        self.result(last)
        self.result(self.begin("C2"))
        self.document(PHASE, ["C1", "C2"], sections(self.report()), last)
        self.finish()
        self.call(
            "start",
            "--phase",
            "system-testing",
            "--mode",
            "production",
            "--scope",
            scope,
            "--input-evidence",
            "spec.md",
            "--target-id",
            "T9",
            expected=1,
        )
        self.start(phase="system-testing", scope=scope)
        self.result(self.begin("S1", phase="system-testing"))


    def test_target_summary_cannot_claim_pass_for_a_failed_final_case(self):
        self.start()
        self.plan()
        failed = self.begin("C1")
        self.result(failed, "不合格", "期待0、実測1")
        self.result(self.begin("C2"))
        self.defect("accept", failed, "--reason", "限定運用中に件数を手動照合", "--approver", "在庫担当者",
                    "--impact", "在庫数が1件多くなる", "--evidence", "run.log")
        self.document(PHASE, ["C1", "C2"], sections(self.report()), failed)
        self.finish(expected=1)
        original = self.doc.read_text(encoding="utf-8")
        self.doc.write_text(
            original.replace(
                f"| T1 | C1 / {failed} | 合格 | 在庫DBを照合 | 合格 |",
                f"| T1 | C1 / {failed} | 在庫DBを照合 | C1の件数不一致を記録 | 不合格 |",
            ),
            encoding="utf-8",
        )
        self.finish()


if __name__ == "__main__":
    unittest.main()
