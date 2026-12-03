"""Phase completion must resolve decisions declared by its actual inputs."""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SETUP = ROOT / "plugins/compass/skills/compass-setup/scripts/setup.py"
BOOKING = ROOT / "tests/fixtures/decision_workflow"
PHASE = "detailed-design"
SCOPE = PHASE + ",implementation"


class PhaseDecisionGateTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.project = Path(temporary.name)
        self.env = {**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1"}
        self.command(sys.executable, "-B", SETUP, "--project", self.project)
        self.scripts = self.project / ".compass/documents/scripts"
        self.docs = self.project / "docs"
        shutil.copytree(BOOKING, self.docs)
        self.basic = self.docs / "basic-design.md"
        self.design = self.docs / "detailed-design.md"
        with self.design.open("a", encoding="utf-8") as file:
            file.write("\n## 再試行仕様\n\n予約APIのタイムアウト時は再試行する。\n")

    def add_handoff(self, source=None):
        path = source or self.basic
        if path != self.basic:
            shutil.copy2(self.basic, path)
        with path.open("a", encoding="utf-8") as file:
            file.write("\n## 設計引継ぎ\n\nIF-01 予約APIがタイムアウトした場合は再試行する。"
                       "上限回数・間隔は詳細設計で確定する。\n")
        return path

    def command(self, *args, expected=0):
        run = subprocess.run([str(x) for x in args], cwd=self.project, env=self.env,
                             capture_output=True, encoding="utf-8", timeout=60)
        out = run.stdout + run.stderr
        self.assertEqual(expected, run.returncode, out)
        return out

    def gate(self, op, *args, expected=0):
        return self.command("uv", "run", self.scripts / "check_phase_gate.py", op,
                            "--work-id", "booking-retry", *args, expected=expected)

    def start(self, *args, phase=PHASE, expected=0):
        return self.gate("start", "--phase", phase, "--mode", "production", "--scope", SCOPE,
                         *args, expected=expected)

    def finish(self, doc=None, expected=0):
        return self.gate("finish", "--phase", PHASE, "--document", doc or self.design,
                         "--evidence", self.design, "--review", "confirmed", expected=expected)

    def event(self, operation, fields, *options):
        path = self.project / "event.json"
        path.write_text(json.dumps(fields, ensure_ascii=False), encoding="utf-8")
        return self.command(sys.executable, "-B", self.scripts / "issue_log.py", operation,
                            "--actor", "検証担当", "--fields", path, *options)

    def test_changing_deadline_after_entry_does_not_discharge_an_unresolved_decision(self):
        row = json.loads(self.event("register", {"作業 ID": "booking-retry", "発生フェーズ": "基本設計",
                              "確認事項": "予約取消の競合時の処置", "判断区分": "開発判断",
                              "決定責任者": "設計担当", "判定工程": PHASE, "判定時点": "完了前"}))
        self.start()
        self.assertIn(row["課題 ID"], self.finish(expected=1))
        self.event("update", {"判定工程": "implementation"}, "--id", row["課題 ID"], "--reason", "後工程へ移管予定")
        self.assertIn(row["課題 ID"], self.finish(expected=1))
        self.start()
        self.assertIn(row["課題 ID"], self.finish(expected=1))
        self.start("--no-external", phase="implementation", expected=1)

    def test_status_no_longer_shows_an_unasked_decision_after_it_has_been_resolved(self):
        row = json.loads(self.event("register", {"作業 ID": "booking-retry", "発生フェーズ": "基本設計",
                              "確認事項": "再試行間隔", "判断区分": "開発判断", "決定責任者": "設計担当",
                              "判定工程": PHASE, "判定時点": "着手前"}))
        key = row["課題 ID"]
        self.assertIn("未照会", self.start(expected=1))
        self.event("decide", {"回答・決定内容": "再試行間隔=1秒", "判断根拠・参照先": "予約APIの運用合意"},
                   "--id", key)
        with self.design.open("a", encoding="utf-8") as doc:
            doc.write("\n再試行間隔=1秒\n")
        self.event("reflect", {"反映先": "docs/detailed-design.md#再試行仕様", "反映確認・証跡": "運用合意の間隔と照合"},
                   "--id", key, "--evidence", self.design)
        status = self.gate("status")
        self.assertNotIn("未照会", status)
        self.assertIn("start", status)
        self.assertIn("着手可", self.start())

    def test_omitted_decision_cannot_disappear_on_restart_or_substitution_of_input(self):
        self.start("--input-evidence", self.add_handoff())
        self.assertIn("上限回数", self.finish(expected=1))
        self.start()
        self.assertIn("上限回数", self.finish(expected=1))
        with self.basic.open("w", encoding="utf-8") as file:
            file.write("# 基本設計書\n\nIF-01 予約の受付。\n")
        self.start("--input-evidence", self.basic)
        self.assertIn("上限回数", self.finish(expected=1))
        self.assertIn("上限回数", self.gate("status"))
        self.start("--no-external", phase="implementation", expected=1)

    def test_submitted_mandatory_item_cannot_be_dropped_on_retry(self):
        self.start()
        original = self.design.read_text(encoding="utf-8")
        self.design.write_text(original + "\n## 設計引継ぎ\n\nIF-01 再試行間隔は詳細設計で確定する。\n",
                               encoding="utf-8")
        self.assertIn("再試行間隔", self.finish(expected=1))
        self.design.write_text(original, encoding="utf-8")
        self.assertIn("再試行間隔", self.finish(expected=1))
        self.start()
        self.assertIn("再試行間隔", self.finish(expected=1))

    def test_an_upstream_specification_provided_only_as_finish_evidence_is_checked(self):
        self.start()
        source = self.add_handoff(self.docs / "受付規程.md")
        result = self.gate("finish", "--phase", PHASE, "--document", self.design,
                           "--evidence", source, "--review", "confirmed", expected=1)
        self.assertIn("上限回数", result)
        self.assertIn("上限回数", self.finish(expected=1))

    def test_input_evidence_is_an_authoritative_source_even_in_a_fixture_directory(self):
        designated = self.project / "fixtures" / "contract.md"
        designated.parent.mkdir()
        self.add_handoff(designated)
        self.start("--input-evidence", designated)
        self.assertIn("上限回数", self.finish(expected=1))

    def test_upstream_retry_policy_requires_both_approved_values_in_the_submitted_design(self):
        self.start("--input-evidence", self.add_handoff())
        self.assertIn("上限回数", self.finish(expected=1))
        row = json.loads(self.event("register", {"作業 ID": "booking-retry", "発生フェーズ": "基本設計",
                              "確認事項": "予約APIの上限回数・間隔", "判断区分": "開発判断", "決定責任者": "設計担当",
                              "判定工程": PHASE, "判定時点": "完了前", "影響する項目・範囲（補足）": "IF-01 予約登録"}))
        decision = row["課題 ID"]
        target = "docs/detailed-design.md#再試行仕様"
        self.event("decide", {"回答・決定内容": "最大3回、1秒間隔", "判断根拠・参照先": "予約APIの通信条件",
                              "反映先": target}, "--id", decision)
        self.assertIn("対応待ち", self.finish(expected=1))
        source = self.project / "reflect.json"
        source.write_text(json.dumps({"反映先": target, "反映確認・証跡": "上限回数と間隔を照合"}), encoding="utf-8")
        reflect = [sys.executable, "-B", self.scripts / "issue_log.py", "reflect", "--id", decision,
                   "--actor", "設計担当", "--fields", source, "--evidence", self.design]
        self.command(*reflect, expected=1)
        old = self.design.read_text(encoding="utf-8")
        self.design.write_text(old.replace("タイムアウト時は再試行する", "タイムアウト時は最大3回、1秒間隔で再試行する"),
                               encoding="utf-8")
        self.command(*reflect)
        self.assertIn("通過", self.finish())
        self.assertIn("着手可", self.start("--no-external", phase="implementation"))
        self.design.write_text(self.design.read_text(encoding="utf-8").replace("1秒間隔", "10秒間隔"), encoding="utf-8")
        self.assertIn("保留", self.start("--no-external", phase="implementation", expected=1))

    def test_an_incidental_test_data_file_cannot_add_a_customer_decision(self):
        fixture = self.project / "fixtures" / "message.txt"
        fixture.parent.mkdir()
        fixture.write_text("宛先は詳細設計で確定する。", encoding="utf-8")
        self.start()
        result = self.gate("finish", "--phase", PHASE, "--document", self.design,
                           "--evidence", fixture, "--review", "confirmed")
        self.assertIn("通過", result)

    def test_windows_text_input_with_explicit_obligation(self):
        self.add_handoff()
        self.basic.write_text(self.basic.read_text(encoding="utf-8"), encoding="utf-16")
        self.start("--input-evidence", self.basic)
        message = self.finish(expected=1)
        self.assertIn("上限回数", message)
        self.assertNotIn("codec", message)

    def test_incidental_windows_result_logs_do_not_become_specifications(self):
        log = self.project / "results.txt"
        for encoding in ("utf-16", "cp932"):
            with self.subTest(log_encoding=encoding):
                log.write_text("試験結果は5件合格。", encoding=encoding)
                task = "independent-" + encoding
                base = ["uv", "run", self.scripts / "check_phase_gate.py"]
                self.command(*base, "start", "--work-id", task, "--phase", PHASE,
                             "--mode", "production", "--scope", PHASE)
                self.assertIn("通過", self.command(*base, "finish", "--work-id", task, "--phase", PHASE,
                                                 "--document", self.design, "--evidence", log, "--review", "confirmed"))

    def test_implementation_task_rechecks_its_linked_entry_source(self):
        source = self.docs / "handoff.md"
        policy = self.docs / "limits.md"
        source.write_text("# 実装の入力\n\n## 参照資料\n\n[運用条件](limits.md)\n", encoding="utf-8")
        policy.write_text("# 運用条件\n\nAPP-01 予約APIの通信条件。\n", encoding="utf-8")
        self.gate("start", "--phase", "implementation", "--mode", "production", "--scope", "implementation",
                  "--no-external", "--input-evidence", source)
        check = ["readiness-check", "--phase", "implementation", "--task-id", "adapter"]
        self.assertIn("着手可", self.gate(*check))
        policy.write_text("# 運用条件\n\nAPP-01 上限回数は実装の着手前に確定する。\n", encoding="utf-8")
        self.assertIn("limits.md", self.gate(*check, expected=1))

    def test_final_report_cannot_end_at_a_generic_hold_while_the_source_requires_a_decision(self):
        self.start("--input-evidence", self.add_handoff())
        self.finish(expected=1)
        handler = ROOT / "plugins/compass/hooks/check_postflight.py"
        def report(body, action):
            event = {"hook_event_name": "Stop", "cwd": str(self.project),
                     "last_assistant_message": "作業 ID　booking-retry\n" + body + "\n次に推奨する作業　" + action}
            raw = subprocess.run([sys.executable, "-I", "-S", "-B", str(handler)], cwd=self.project, env=self.env,
                                 input=json.dumps(event), text=True, encoding="utf-8", capture_output=True, check=True)
            return json.loads(raw.stdout)
        blocked = report("詳細設計は保留。", "開発側が詳細設計の保留理由を確認する。")
        self.assertEqual("block", blocked.get("decision"), blocked)
        self.assertIn("上限回数", blocked["reason"])
        delayed = report("再試行の上限回数と間隔は未確定。",
                         "開発側が詳細設計の上限回数と間隔を次工程で決定する。")
        self.assertEqual("block", delayed.get("decision"), delayed)
        self.assertEqual({}, report("再試行の上限回数と間隔の決定が必要。",
                                     "開発側が詳細設計の上限回数と間隔を確定する。"))

    def test_required_result_cannot_consist_only_of_a_deferral(self):
        self.start()
        content = self.design.read_text(encoding="utf-8")
        known = "枠を検証し登録。登録成功時にIDを返す。"
        self.assertIn(known, content)
        for placeholder in ("決定は後日", "別途検討", "次工程に持ち越し", "保留中"):
            with self.subTest(placeholder=placeholder):
                self.design.write_text(content.replace(known, placeholder), encoding="utf-8")
                self.assertIn("処理順・分岐", self.finish(expected=1))
        self.design.write_text(content.replace(known, "競合中は「保留」と表示し、登録済みのIDを返す。"),
                               encoding="utf-8")
        self.assertIn("通過", self.finish())
