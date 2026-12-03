"""Exercise a single booking ledger through the installed gate, customer view and final report."""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from xml.etree import ElementTree
from zipfile import ZipFile


ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "tests/fixtures/decision_workflow"
SETUP = ROOT / "plugins/compass/skills/compass-setup/scripts/setup.py"
REPORT = """
import json, sys
from pathlib import Path
sys.path.insert(0, str(Path('.compass/workflow/postflight/scripts').resolve()))
import report
work, status, action, *body = sys.argv[1:]
pending, phase = report.work_state(Path.cwd(), work)
if action == 'from-ledger':
    action = report.recommend(report.first_pending(pending))
data = dict(status=status, result=body[0] if body else '今回の工程結果を確認した。', verification='台帳と成果物を照合した。',
            unperformed='なし', unknowns='なし', next_action=action)
report.validate_report(data, pending, phase)
print(report.render(data))
"""


class InstalledBookingProject(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name) / "備品予約"
        self.root.mkdir()
        self.env = {**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1",
                    "PYTHONDONTWRITEBYTECODE": "1"}
        self.command(sys.executable, SETUP, "--project", self.root)
        self.scripts = self.root / ".compass/documents/scripts"
        self.log = self.root / ".compass/records/issue-log.md"
        shutil.copytree(FIXTURES, self.root / "docs")

    def command(self, *args, expected=0):
        run = subprocess.run(list(map(str, args)), cwd=self.root, env=self.env, timeout=60,
                             capture_output=True, encoding="utf-8")
        self.assertEqual(run.returncode, expected, run.stdout + run.stderr)
        return run.stdout

    def event(self, ticket, action, fields, *options, expected=0):
        source = self.root.parent / "入力.json"
        source.write_text(json.dumps(fields, ensure_ascii=False), encoding="utf-8")
        self.command(sys.executable, self.scripts / "issue_log.py", action, "--id", ticket,
                     "--actor", "記録担当", "--fields", source, *options, expected=expected)

    def gate(self, work, phase, action, *options, expected=0):
        return self.command("uv", "run", self.scripts / "check_phase_gate.py", action,
                            "--work-id", work, "--phase", phase, *options, expected=expected)

    def customer_rows(self):
        self.command("uv", "run", self.scripts / "export_excel.py", "--audience", "customer", self.log)
        with ZipFile(self.root / "books/顧客確認事項一覧.xlsx") as book:
            sheet_names = ElementTree.fromstring(book.read("xl/workbook.xml")).findall(".//{*}sheet")
            return {s.get("name"): "".join(ElementTree.fromstring(
                book.read(f"xl/worksheets/sheet{i}.xml")).itertext()) for i, s in enumerate(sheet_names, 1)}


class DecisionWorkflowTests(InstalledBookingProject):
    def test_waiting_answer_reflection_and_delegated_design(self):
        req = "requirements-definition"
        doc = self.root / "docs/requirements.md"
        accepted = doc.read_text(encoding="utf-8")
        doc.write_text(accepted.replace("v1.1", "v1.0").replace("受取開始の24時間前", "受取開始直前")
                       .replace("10:00は受付、10:01は期限経過として拒否する。", "いずれも取消を受け付ける。"),
                       encoding="utf-8")
        self.event("Q-021", "register", {"作業 ID": "cancel", "発生フェーズ": "investigation",
                   "判断区分": "顧客判断", "決定責任者": "予約業務責任者", "確認事項": "取消期限の選択",
                   "判定工程": req, "判定時点": "完了前", "共有範囲": "顧客共有",
                   "顧客向け確認事項": "取消期限は24時間前または開始直前のどちらですか？",
                   "顧客向け回答期限": "要件定義レビューまで"})
        finish = ("--document", doc, "--evidence", doc, "--review", "confirmed")
        self.assertIn("着手可", self.gate("cancel", req, "start", "--scope", req, "--mode", "production"))
        question = "Q-021　取消期限は24時間前または開始直前のどちらですか？"
        self.assertIn(question, self.gate("cancel", req, "finish", *finish, expected=1))
        self.command(sys.executable, "-c", REPORT, "cancel", "確認待ち", "from-ledger", expected=1)
        shown = self.command(sys.executable, "-c", REPORT, "cancel", "確認待ち", "from-ledger", question)
        self.assertIn(question, shown.split("次に推奨する作業")[0])
        self.event("Q-021", "ask", {"確認先": "予約業務責任者"}, "--reason", "直前に表示したQ-021の取消期限の質問")
        self.assertIn("Q-021", self.gate("cancel", req, "finish", *finish, expected=1))
        self.assertIn("Q-021", self.customer_rows()["確認待ち"])
        waiting = self.command(sys.executable, "-c", REPORT, "cancel", "確認待ち", "from-ledger")
        self.assertIn("予約業務責任者", waiting.splitlines()[-1])
        self.assertIn("要件定義レビューまで", waiting.splitlines()[-1])
        self.assertNotIn(question, waiting.split("次に推奨する作業")[0])

        self.event("Q-021", "decide", {"確認先": "予約業務責任者", "回答・決定内容": "受取開始の24時間前まで取消を受け付ける。期限ちょうどを含む。",
                   "判断根拠・参照先": "業務責任者が貸出準備時間を確保するため採用。",
                   "顧客向け決定内容": "受取開始の24時間前まで。期限ちょうどを含む。", "反映先": "R-12・AC-12"},
                   "--answer-quote", "貸出準備のため24時間前まで。期限ちょうどは受け付けます。")
        self.assertIn("Q-021", self.gate("cancel", req, "finish", *finish, expected=1))
        external = self.customer_rows()
        self.assertNotIn("Q-021", external["確認待ち"])
        self.assertIn("期限ちょうど", external["決定履歴"])
        next_action = self.command(sys.executable, "-c", REPORT, "cancel", "保留", "from-ledger").splitlines()[-1]
        for word in ("Q-021", "開発側", "反映"):
            self.assertIn(word, next_action)

        doc.write_text(accepted, encoding="utf-8")
        self.event("Q-021", "reflect", {"反映先": "docs/requirements.md#R-12 ← 受取開始の24時間前まで取消を受け付ける\n"
                                               "docs/requirements.md#AC-12 ← 期限ちょうどを含む", "反映確認・証跡": "期限ちょうどの受付を照合",
                   "顧客向け反映先": "R-12"}, "--evidence", doc)
        self.assertIn("通過", self.gate("cancel", req, "finish", *finish))
        self.assertIn("R-12", self.customer_rows()["決定履歴"])
        self.assertTrue(self.command(sys.executable, "-c", REPORT, "cancel", "完了", "追加作業なし")
                        .strip().endswith("追加作業なし"))

        phase = "detailed-design"
        design = self.root / "docs/detailed-design.md"
        self.event("Q-022", "register", {"作業 ID": "storage", "発生フェーズ": phase, "判断区分": "開発判断",
                   "決定責任者": "開発側", "確認事項": "予約テーブルの方式", "共有範囲": "内部限定",
                   "判定工程": phase, "判定時点": "完了前"})
        self.event("Q-022", "decide", {"回答・決定内容": "備品IDと受取枠の組を一意にする。",
                   "判断根拠・参照先": "同時申込みを1件に制限する。"})
        self.event("Q-022", "reflect", {"反映先": "D-07", "反映確認・証跡": "詳細設計レビュー済み"},
                   "--evidence", design)
        self.gate("storage", phase, "start", "--mode", "production", "--scope", f"{phase},implementation")
        self.assertIn("通過", self.gate("storage", phase, "finish", "--review", "confirmed",
                                     "--document", design, "--evidence", design))
        self.assertNotIn("Q-022", "".join(self.customer_rows().values()))
        action = "開発側が D-07 に従って予約テーブルの一意制約を実装する。"
        self.assertTrue(self.command(sys.executable, "-c", REPORT, "storage", "進行中", action)
                        .strip().endswith(action))
        self.command(sys.executable, "-c", REPORT, "storage", "完了", "追加作業なし", expected=1)
