"""Exercise decision deadlines and subsequent phase entry through the public RDC CLI."""

import hashlib
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from contextlib import closing
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SETUP = ROOT / "plugins/compass/skills/compass-setup/scripts/setup.py"
REQUIREMENTS = "requirements-definition"
DESIGN = "detailed-design"
SCOPE = f"{REQUIREMENTS},{DESIGN},implementation"
LEDGER_COLUMNS = (
    "課題 ID", "作業 ID", "発生フェーズ", "状態", "確認事項", "判断区分", "決定責任者",
    "判定工程", "判定時点", "確認先", "確認日", "回答・決定日", "回答・決定内容",
    "判断根拠・参照先", "反映先", "反映確認・証跡", "確認版", "共有範囲",
    "影響する項目・範囲（補足）", "次の確認・対応予定（補足）",
)


class IssueGateTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.project = Path(temporary.name)
        self.env = {**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1"}
        subprocess.run([sys.executable, str(SETUP), "--project", str(self.project)],
                       check=True, env=self.env, capture_output=True)
        self.compass = self.project / ".compass"
        self.log = self.compass / "records/issue-log.md"
        self.rows = {}
        self.requirements = self.document(REQUIREMENTS)
        self.proof = self.requirements
        self.design = self.document(DESIGN)

    def document(self, phase):
        if phase == DESIGN:
            fixtures = ROOT / "tests/fixtures/decision_workflow"
            shutil.copytree(fixtures / "figures", self.project / "figures", dirs_exist_ok=True)
            shutil.copy2(fixtures / "database-design.md", self.project / "database-design.md")
            return Path(shutil.copy2(fixtures / "detailed-design.md", self.project / f"{phase}.md"))
        template = (self.compass / f"workflow/phase/{phase}/references/template.md").read_text(encoding="utf-8")
        sections = re.split(r"^## (.+)$", template, flags=re.MULTILINE)
        output = [sections[0]]
        examples = {
            "要求の情報源（必須）": ["REQ-12", "店舗責任者", "店舗予約の仕様 v1 の取消料金", "FR-12", "該当なし（仕様書に記載）"],
            "全体構成（必須）": ["予約管理", "予約の取消と料金を管理する。", "対象は予約管理のみ。", "－"],
            "機能要件（必須）": ["FR-12", "予約管理", "取消料金", "予約取消は前日まで無料。料金を表示する。", "REQ-12", "AC-12", "－"],
            "受け入れ条件（本番必須）": ["AC-12", "前日の取消料金", "前日の予約", "予約を取り消す", "予約取消は前日まで無料。料金表示は0円。", "FR-12", "－"],
            "部品仕様（必須）": ["D-07", "予約の登録", "B-03", "同じ予約枠の二重登録を防ぐ"],
        }
        for title, body in zip(sections[1::2], sections[2::2]):
            output.extend(["## " + title, ""])
            if title == "概要（必須）":
                output.extend([
                    "### 背景・課題", "", "現在の案内では取消料金を確認できない。", "",
                    "### 目的", "", "予約取消時に発生する料金を明確にする。", "",
                    "### 利用者・役割", "", "予約者と店舗担当者。", "",
                    "### 対象範囲", "", "| 区分 | 内容 |", "| --- | --- |",
                    "| 対象範囲 | 取消の受付と料金の表示。 |", "| 対象範囲外 | 予約代金の決済。 |", "",
                ])
                continue
            if title.endswith(("（補足）", "（試作必須）")):
                output.extend(["対象外（店舗予約の本番仕様で今回使用しない）", ""])
                continue
            rows = [line for line in body.splitlines() if line.startswith("|")]
            output.extend(rows[:2])
            for row in rows[2:]:
                values = examples.get(title, [cell.strip() or "店舗予約の仕様 v1"
                                              for cell in row.strip("|").split("|")])
                output.append("| " + " | ".join(values) + " |")
            output.append("")
        path = self.project / f"{phase}.md"
        path.write_text("\n".join(output), encoding="utf-8")
        return path

    def write_ledger(self):
        lines = ["# 課題管理表", "", "## 課題一覧", "",
                 "| " + " | ".join(LEDGER_COLUMNS) + " |", "| " + " | ".join(["---"] * len(LEDGER_COLUMNS)) + " |"]
        for row in self.rows.values():
            lines.append("| " + " | ".join(row.get(column, "") for column in LEDGER_COLUMNS) + " |")
        self.log.write_text("\n".join(lines) + "\n", encoding="utf-8")

    def add(self, key="Q-021", *, phase=REQUIREMENTS, timing="完了前", work="booking", kind="顧客判断"):
        row = {
            "課題 ID": key, "作業 ID": work, "発生フェーズ": phase, "判定工程": phase, "判定時点": timing,
            "判断区分": kind, "決定責任者": "店舗責任者" if kind == "顧客判断" else "設計担当",
            "状態": "確認待ち", "確認事項": "予約条件の確認", "確認先": "店舗責任者",
            "確認日": "2026-11-20", "共有範囲": "内部限定",
        }
        self.rows[key] = row
        self.write_ledger()
        return row

    def complete(self, row, target="FR-12 / AC-12", decision="予約取消は前日まで無料", basis="店舗規程のレビュー"):
        source = self.design if target == "D-07" else self.proof
        row.update({
            "状態": "完了", "回答・決定日": "2026-11-21", "回答・決定内容": decision,
            "判断根拠・参照先": basis, "反映先": target, "反映確認・証跡": source.name,
            "確認版": json.dumps({source.name: hashlib.sha256(source.read_bytes()).hexdigest()}, ensure_ascii=False),
        })
        self.write_ledger()

    def gate(self, verb, *args, expected=0, work="booking"):
        cmd = ["uv", "run", str(self.compass / "documents/scripts/check_phase_gate.py"),
               verb, "--work-id", work, *map(str, args)]
        result = subprocess.run(cmd, env=self.env, cwd=self.project, text=True, encoding="utf-8",
                                capture_output=True, timeout=30)
        output = result.stdout + result.stderr
        self.assertEqual(result.returncode, expected, output)
        return output

    def start(self, phase=REQUIREMENTS, *args, expected=0):
        return self.gate("start", "--phase", phase, "--mode", "production", "--scope", SCOPE,
                         *args, expected=expected)

    def finish(self, phase=REQUIREMENTS, *args, expected=0):
        return self.gate("finish", "--phase", phase, "--document", f"{phase}.md", "--evidence", f"{phase}.md",
                         "--review", "confirmed", *args, expected=expected)

    def test_customer_reply_and_reflection_are_separate_finish_conditions(self):
        row = self.add()
        self.start()
        self.assertIn("Q-021", self.finish(expected=1))
        row.update({"状態": "対応待ち", "回答・決定日": "2026-11-21", "回答・決定内容": "前日まで無料",
                    "判断根拠・参照先": "店舗責任者の回答"})
        self.write_ledger()
        status = self.gate("status")
        self.assertIn("対応待ち", status)
        self.assertNotIn("確認待ち", status)
        self.assertIn("反映", self.finish(expected=1))
        self.complete(row)
        self.assertIn("通過", self.finish())
        self.assertIn("着手可", self.start(DESIGN))

    def test_entry_deadline_is_scoped_to_the_work_and_the_phase(self):
        self.add("Q-090", timing="着手前", work="other")
        self.add("Q-091", phase="implementation", timing="着手前")
        self.add("Q-021", timing="完了前")
        entry = self.add("Q-020", timing="着手前", kind="事実確認")
        output = self.start(expected=1)
        self.assertIn("Q-020", output)
        for key in ("Q-090", "Q-091", "Q-021"):
            self.assertNotIn(key, output)
        self.complete(entry)
        self.start()
        self.assertIn("Q-021", self.finish(expected=1))

    def test_internal_design_can_pass_while_implementation_is_still_open(self):
        design = self.add("Q-022", phase=DESIGN, kind="開発判断")
        self.add("Q-023", phase="implementation", kind="開発判断")
        self.start()
        self.finish()
        self.start(DESIGN)
        self.assertIn("Q-022", self.finish(DESIGN, expected=1))
        self.complete(design, "D-07", "備品IDと受取枠の組を一意にする", "同時登録時に重複を防ぐ設計レビュー")
        self.finish(DESIGN)
        self.start("implementation", "--no-external")
        status = self.gate("status")
        self.assertIn(f"{DESIGN} 通過", status)
        self.assertIn("implementation 作業中", status)

    def test_only_changed_relevant_decisions_invalidate_the_dependent_phase(self):
        first = self.add()
        self.complete(first)
        self.start()
        self.finish()
        self.start(DESIGN)
        other = self.add("Q-090", work="other")
        self.complete(other)
        self.assertIn(f"{REQUIREMENTS} 通過", self.gate("status"))
        first["状態"] = "確認待ち"
        self.write_ledger()
        self.assertIn("Q-021", self.start(DESIGN, expected=1))
        self.assertIn(f"{REQUIREMENTS} 保留", self.gate("status"))
        self.complete(first)
        first["回答・決定内容"] = "予約取消は当日も無料"
        self.write_ledger()
        self.assertIn("Q-021", self.start(DESIGN, expected=1))
        self.assertIn("Q-021", self.finish(expected=1))
        self.proof.write_text(self.proof.read_text(encoding="utf-8").replace("前日まで無料", "当日も無料"), encoding="utf-8")
        self.complete(first, decision="予約取消は当日も無料")
        self.finish()
        self.assertIn(f"{DESIGN} 保留", self.gate("status"))
        self.start(DESIGN)

    def test_missing_evidence_and_later_changes_cannot_authorize_work(self):
        row = self.add()
        self.complete(row)
        self.start()
        self.finish()
        original = self.proof.read_bytes()
        self.proof.write_text("改訂中", encoding="utf-8")
        self.assertIn(self.proof.name, self.gate("status"))
        self.assertIn("Q-021", self.start(DESIGN, expected=1))
        self.assertIn("Q-021", self.finish(expected=1))
        self.proof.write_bytes(original)
        self.complete(row)
        self.finish()
        self.log.unlink()
        self.assertIn("Q-021", self.gate("status"))
        self.assertIn("Q-021", self.finish(expected=1))

    def test_explicit_links_survive_held_attempts_and_omitted_options(self):
        pending = self.add("Q-085", work="other")
        self.assertIn("Q-086", self.start(REQUIREMENTS, "--issue-id", "Q-085", "--issue-id", "Q-086", expected=1))
        self.assertIn("Q-086", self.gate("status"))
        second = self.add("Q-086", work="other")
        self.complete(second)
        self.start()
        self.assertIn("Q-085", self.finish(expected=1))
        self.complete(pending)
        self.finish()
        self.log.unlink()
        self.assertIn("Q-085", self.start(DESIGN, expected=1))

    def test_a_completion_label_alone_cannot_pass_a_linked_legacy_record(self):
        self.log.write_text(
            "## 課題一覧\n\n| 課題 ID | 状態 | 確認先 | 回答・決定日 | 回答・決定内容 | 判断根拠・参照先 |\n"
            "| --- | --- | --- | --- | --- | --- |\n"
            "| Q-043 | 完了 | 店舗責任者 | 2026-11-21 | 取消可能 | 店舗規程 |\n", encoding="utf-8")
        self.start()
        output = self.finish(REQUIREMENTS, "--issue-id", "Q-043", expected=1)
        self.assertIn("Q-043", output)
        self.assertIn("反映", output)

    def test_finish_deadline_discovered_at_start_cannot_disappear_before_the_review(self):
        self.add()
        self.start()
        self.log.unlink()
        self.assertIn("Q-021", self.finish(expected=1))

    def test_completed_customer_decision_requires_an_answer_source_and_date(self):
        row = self.add()
        self.complete(row)
        self.start()
        row.update({"確認先": "", "回答・決定日": "日付"})
        self.write_ledger()
        output = self.finish(expected=1)
        self.assertIn("確認先", output)
        self.assertIn("回答・決定日", output)
        row.update({"確認先": "Codex", "回答・決定日": "2026-11-21"})
        self.write_ledger()
        self.assertIn("確認先", self.finish(expected=1))

    def test_sharing_edits_leave_the_gate_valid_but_a_new_decision_needs_review(self):
        def event(operation, fields, *options):
            data = self.project / "入力.json"
            data.write_text(json.dumps(fields, ensure_ascii=False), encoding="utf-8")
            result = subprocess.run(
                [sys.executable, str(self.compass / "documents/scripts/issue_log.py"), operation, "--id", "Q-021",
                 "--actor", "受付担当", "--date", "2026-11-21", "--fields", str(data), *options],
                env=self.env, cwd=self.project, text=True, encoding="utf-8", capture_output=True,
            )
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

        event("register", {"確認事項": "取消時の料金", "作業 ID": "booking", "発生フェーズ": REQUIREMENTS,
                           "判定工程": REQUIREMENTS, "判定時点": "完了前", "判断区分": "顧客判断",
                           "決定責任者": "店舗責任者"})
        answer = {"確認先": "店舗責任者", "回答・決定内容": "予約取消は前日まで無料", "判断根拠・参照先": "店舗規程"}
        applied = {"反映先": "FR-12 / AC-12", "反映確認・証跡": "機能要件と受け入れ条件を照合"}
        event("decide", answer, "--answer-quote", "前日まで無料です")
        event("reflect", applied, "--evidence", self.requirements.name)
        self.start()
        self.finish()
        event("update", {"顧客向け決定内容": "店舗規程により前日まで無料"}, "--reason", "共有用の表現を調整")
        self.assertIn(f"{REQUIREMENTS} 通過", self.gate("status"))
        event("reopen", {}, "--reason", "料金規程を再検討")
        self.assertIn("未照会", self.gate("status"))
        # A second deliberation on the same day is distinct from a delayed retry of the first.
        event("decide", answer, "--answer-quote", "前日まで無料です", "--operation-id", "second-review-decision")
        event("reflect", applied, "--evidence", self.requirements.name, "--operation-id", "second-review-reflection")
        self.assertIn(f"{REQUIREMENTS} 保留", self.gate("status"))
        self.assertIn("通過", self.finish())

    def test_ledger_evidence_uses_the_linked_decision_or_the_explicit_whole_file(self):
        other = self.add("Q-090", work="other")
        self.start()
        self.finish(REQUIREMENTS, "--evidence", self.log)
        self.complete(other)
        self.assertIn(f"{REQUIREMENTS} 保留", self.gate("status"))
        linked = self.add()
        self.complete(linked)
        self.finish(REQUIREMENTS, "--evidence", self.log)
        self.add("Q-091", work="other")
        self.assertIn(f"{REQUIREMENTS} 通過", self.gate("status"))
        linked["状態"] = "未照会"
        self.write_ledger()
        self.assertIn("Q-021", self.start(DESIGN, expected=1))

    def compact(self):
        result = subprocess.run([sys.executable, str(self.compass / "documents/scripts/issue_log.py"),
                                 "compact", "--project", str(self.project)], cwd=self.project, env=self.env,
                                text=True, encoding="utf-8", capture_output=True)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_compact_preserves_passed_and_held_gates_and_a_preexisting_stale_snapshot(self):
        self.complete(self.add())
        gate_args = ("--phase", REQUIREMENTS, "--mode", "production", "--scope", REQUIREMENTS,
                     "--input-evidence", self.log)
        self.gate("start", *gate_args, work="older")
        self.gate("finish", "--phase", REQUIREMENTS, "--document", self.requirements,
                  "--evidence", self.log, "--review", "confirmed", work="older")
        self.add("Q-090", work="other", timing="着手前")
        self.start(REQUIREMENTS, "--input-evidence", self.log)
        self.finish(REQUIREMENTS, "--evidence", self.log)
        self.gate("start", *gate_args, work="other", expected=1)
        before = {work: self.gate("status", work=work) for work in ("booking", "other", "older")}
        self.assertIn(f"{REQUIREMENTS} 通過", before["booking"])
        self.assertIn("確認待ち", before["other"])
        self.assertIn("確認した版から変更された", before["older"])
        db = self.compass / "records/phase-gates.sqlite3"

        def gate_records():
            with closing(sqlite3.connect(db)) as conn:
                return dict(conn.execute("SELECT work_id,value FROM phase_gates"))

        saved = gate_records()
        name = self.log.relative_to(self.project).as_posix()
        passed = json.loads(saved["booking"])
        self.assertEqual(passed["inputs"][name], hashlib.sha256(self.log.read_bytes()).hexdigest())
        self.assertEqual(passed["evidence"][name], "issue-rows-v1")
        self.compact()
        self.assertNotEqual(passed["inputs"][name], hashlib.sha256(self.log.read_bytes()).hexdigest())
        self.assertEqual({work: self.gate("status", work=work) for work in before}, before)
        self.assertEqual(gate_records(), saved)
        with self.log.open("a", encoding="utf-8") as file:
            file.write("\n手書きの追記。\n")
        self.assertIn("確認した版から変更された", self.gate("status"))

    def test_issue_only_database_is_unregistered_but_a_foreign_or_damaged_database_is_an_error(self):
        self.add()
        self.compact()
        db = self.compass / "records/phase-gates.sqlite3"
        self.assertTrue(db.is_file())
        self.assertIn("判定記録がない", self.gate("status"))
        with closing(sqlite3.connect(db)) as conn:
            conn.execute("CREATE TABLE test_orphan (value TEXT)")
        self.assertIn("phase_gates", self.gate("status", expected=1))
        db.write_bytes(b"broken database")
        self.assertIn("保留", self.gate("status", expected=1))

    def test_repeating_an_unchanged_finish_after_compaction_keeps_the_next_gate_open(self):
        self.add("Q-090", work="other")
        self.start()
        self.finish(REQUIREMENTS, "--evidence", self.log)
        self.start(DESIGN)
        self.compact()
        self.assertIn(f"{DESIGN} 作業中", self.gate("status"))
        self.finish(REQUIREMENTS, "--evidence", self.log)
        self.assertIn(f"{DESIGN} 作業中", self.gate("status"))

    def test_stdlib_report_reader_checks_passed_work_and_cross_work_links(self):
        row = self.add("Q-088", work="external")
        self.complete(row)
        self.start(REQUIREMENTS, "--issue-id", "Q-088")
        self.finish()
        code = (
            "import json, sys; from pathlib import Path; "
            "sys.path.insert(0, str(Path('.compass/documents/scripts').resolve())); "
            "from gate_snapshot import inspect_work; from issue_log import read_ledger, LEDGER; "
            "remaining, links = inspect_work(Path.cwd(), 'booking', *read_ledger(LEDGER)); "
            "print(json.dumps([remaining,sorted(links)], ensure_ascii=False))"
        )
        def inspect():
            result = subprocess.run([sys.executable, "-S", "-c", code], env=self.env, cwd=self.project,
                                    text=True, encoding="utf-8", capture_output=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            return json.loads(result.stdout)
        self.assertEqual(inspect(), [[DESIGN, "未着手"], ["Q-088"]])
        self.proof.write_text("照合後に変更", encoding="utf-8")
        self.assertEqual(inspect(), [[REQUIREMENTS, "保留"], ["Q-088"]])


if __name__ == "__main__":
    unittest.main()
