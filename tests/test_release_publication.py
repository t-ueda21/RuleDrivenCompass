"""Release publication decisions through RDC's document checker and phase gate."""

import json
import os
import sqlite3
import subprocess
import tempfile
import unittest
from contextlib import closing
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
FRAMEWORK = ROOT / "plugins/compass/skills/compass-setup/assets/compass"
SCRIPTS = FRAMEWORK / "documents/scripts"
TEMPLATE = FRAMEWORK / "workflow/phase/release/references/template.md"
DECISION = "利用可能な状態かの判定"
EXCEPTIONS = "最終確認の例外承認（補足）"
EXCEPTION = ("通知の受信", "受信が遅れるため社内利用に限定", "利用者は画面で直接確認できる", "運用責任者 田中")


class ReleasePublicationTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.project = Path(temporary.name)
        self.env = {**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1"}
        self.evidence = self.project / "run.log"
        self.evidence.write_text("Windows 11 で配布版を起動して通知を確認した。", encoding="utf-8")

    def document(self, decision, checks=(("配布版の起動", "合格"),), exceptions=(), name="release.md"):
        document = ["# リリース書"]
        for section in TEMPLATE.read_text(encoding="utf-8").split("\n## ")[1:]:
            title, body = section.split("\n", 1)
            if title == EXCEPTIONS:
                continue  # Keep the original document format unless an exception is requested.
            document.append("## " + title)
            if title.endswith("（補足）"):
                document.append("対象外（社内チームへのファイル配布のみ）")
                continue
            lines = [line for line in body.splitlines() if line.startswith("|")]
            table = lines[:2]
            if title == "最終確認（必須）":
                rows = [
                    [item, "v1 / Windows 11", "手順書 1 節", "run.log の観測値", verdict,
                     "run.log", "対象外（確認を実施済み）"] for item, verdict in checks
                ]
            else:
                rows = []
                for line in lines[2:]:
                    cells = [cell.strip() or "v1 配布資料 / run.log" for cell in line.strip("|").split("|")]
                    if cells[0] == DECISION:
                        rows.extend([[DECISION, value] for value in decision])
                    else:
                        rows.append(cells)
            table.extend("| " + " | ".join(row) + " |" for row in rows)
            document.append("\n".join(table))
        if exceptions:
            document.extend([
                "## " + EXCEPTIONS,
                "| 確認項目 | 残存リスク・適用条件 | 受容理由 | 承認者 |\n"
                "| --- | --- | --- | --- |\n" +
                "\n".join("| " + " | ".join(row) + " |" for row in exceptions),
            ])
        path = self.project / name
        path.write_text("\n\n".join(document) + "\n", encoding="utf-8")
        return path

    def command(self, script, *args):
        result = subprocess.run(["uv", "run", str(SCRIPTS / script), *map(str, args)],
                                cwd=self.project, env=self.env, capture_output=True,
                                encoding="utf-8", timeout=45)
        return result.returncode, result.stdout + result.stderr

    def gate(self, command, *args):
        return self.command("check_phase_gate.py", command, "--work-id", "release-v1", *args)

    def start(self):
        code, output = self.gate("start", "--phase", "release", "--scope", "release", "--mode", "independent")
        self.assertEqual(code, 0, output)

    def finish(self, *documents, review="confirmed"):
        args = [arg for path in documents for arg in ("--document", path.name)]
        return self.gate("finish", "--phase", "release", *args, "--evidence", self.evidence.name, "--review", review)

    def assert_release(self, result, expected, *, review="確認済み", pass_gate=False):
        code, output = result
        self.assertEqual(code, 0 if pass_gate else 1, output)
        self.assertIn("release " + ("通過" if pass_gate else "保留"), output)
        self.assertIn("工程レビュー " + review, output)
        self.assertIn("公開可否 " + expected, output)

    def test_complete_negative_record_never_authorizes_publication(self):
        self.start()
        document = self.document(["公開不可"], checks=[("配布版の起動", "不合格")])
        code, output = self.command("check_document.py", "release", document.name)
        self.assertEqual(code, 0, output)
        self.assertIn("文書の公開可否 公開不可", output)
        self.assert_release(self.finish(document), "公開不可")
        _, status = self.gate("status")
        self.assertIn("公開可否 公開不可", status)

    def test_positive_document_and_review_are_separate(self):
        self.start()
        for value in ("公開可", "利用可能", "リリース可", "**公開可**"):
            with self.subTest(value=value):
                document = self.document([value])
                self.assert_release(self.finish(document), "公開可", pass_gate=True)
        self.assert_release(self.finish(document, review="pending"), "保留", review="確認待ち")

    def test_complete_hold_and_unknown_decisions_do_not_authorize_publication(self):
        self.start()
        for values in (["保留"], ["判定保留（承認日の確定待ち）"], ["利用できそう"], [""], []):
            with self.subTest(values=values):
                document = self.document(values)
                if values == ["保留"]:
                    code, output = self.command("check_document.py", "release", document.name)
                    self.assertEqual(code, 0, output)
                self.assert_release(self.finish(document), "保留")

    def test_final_hold_records_the_reason_without_authorizing_publication(self):
        self.start()
        document = self.document(["保留"], checks=[("配布版の起動", "保留")])
        content = document.read_text(encoding="utf-8").replace(
            "対象外（確認を実施済み）", "予備機の到着待ち。対象機種の起動を確認できていない。"
        )
        document.write_text(content, encoding="utf-8")
        code, output = self.command("check_document.py", "release", document.name)
        self.assertEqual(code, 0, output)
        self.assertIn("文書の公開可否 保留", output)
        self.assert_release(self.finish(document), "保留")

    def test_explicit_denial_wins_over_conflicts_and_other_document_errors(self):
        self.start()
        okay = self.document(["公開可"], name="part-a.md")
        for values in (["利用不可"], ["公開不可（通知に障害）"], ["公開可", "公開不可"], ["公開可／公開不可"]):
            with self.subTest(values=values):
                denied = self.document(values, name="part-b.md")
                self.assert_release(self.finish(okay, denied), "公開不可")
        with okay.open("a", encoding="utf-8") as document:
            document.write("\n## リリース判定（必須）\n\n| 記録項目 | 内容 |\n| --- | --- |\n"
                           "| 利用可能な状態かの判定 | 公開不可 |\n")
        self.assert_release(self.finish(okay), "公開不可")

    def test_unaccepted_failed_final_check_blocks_overall_go(self):
        self.start()
        for verdict in ("不合格", "失敗", "NG"):
            with self.subTest(verdict=verdict):
                document = self.document(["公開可"], checks=[("通知の受信", verdict)])
                result = self.finish(document)
                self.assert_release(result, "公開不可")
                self.assertIn("通知の受信", result[1])

    def test_missing_or_unresolved_checks_cannot_be_accepted_as_exceptions(self):
        self.start()
        for checks in ([], [("通知の受信", "")], [("通知の受信", "判定不能")], [("通知の受信", "確認した")]):
            with self.subTest(checks=checks):
                document = self.document(["公開可"], checks=checks, exceptions=[EXCEPTION])
                self.assert_release(self.finish(document), "保留")

    def test_specific_exception_requires_an_explicit_overall_go(self):
        self.start()
        checks = [("通知の受信", "不合格"), ("配布版の起動", "合格")]
        for values, expected in [(["公開可"], "公開可"), (["公開不可"], "公開不可"),
                                 (["保留"], "保留"), ([], "保留"), (["利用可能"], "公開不可")]:
            with self.subTest(values=values):
                document = self.document(values, checks=checks, exceptions=[EXCEPTION])
                self.assert_release(self.finish(document), expected, pass_gate=expected == "公開可")

    def test_every_failed_item_requires_its_own_complete_risk_acceptance(self):
        self.start()
        checks = [("通知の受信", "不合格")]
        for exceptions in ([("別の項目", *EXCEPTION[1:])], [EXCEPTION, EXCEPTION],
                           [("通知の受信", "", *EXCEPTION[2:])],
                           [(*EXCEPTION[:2], "対象外（記録省略）", EXCEPTION[3])],
                           [(*EXCEPTION[:3], "確認待ち")], [(*EXCEPTION[:3], "**確認待ち**")],
                           [(*EXCEPTION[:3], "[確認待ち](review.md)")]):
            with self.subTest(exceptions=exceptions):
                document = self.document(["公開可"], checks=checks, exceptions=exceptions)
                self.assert_release(self.finish(document), "公開不可")
        for extra_item in ("配布版の起動", "通知の受信"):
            with self.subTest(extra_item=extra_item):
                document = self.document(["公開可"], checks=checks + [(extra_item, "不合格")], exceptions=[EXCEPTION])
                self.assert_release(self.finish(document), "公開不可")

    def test_risk_acceptance_requires_visible_values_and_exactly_four_cells(self):
        self.start()
        checks = [("通知の受信", "不合格")]
        for approval in (
            (*EXCEPTION[:3], "<!-- TODO -->"), (*EXCEPTION[:3], "---"),
            (EXCEPTION[0], "<span></span>", *EXCEPTION[2:]), (*EXCEPTION[:2], "___", EXCEPTION[3]),
            (*EXCEPTION[:3], "<script>OpsA</script>"), (*EXCEPTION[:3], "<span hidden>OpsA</span>"),
            (*EXCEPTION[:3], "承認者未定"), (*EXCEPTION, "承認待ち"), EXCEPTION[:3],
        ):
            with self.subTest(approval=approval):
                document = self.document(["公開可"], checks=checks, exceptions=[approval])
                self.assert_release(self.finish(document), "公開不可")
                code, output = self.command("check_document.py", "release", document.name)
                self.assertEqual(code, 1, output)
                self.assertIn("文書の公開可否 公開不可", output)
        valid = (EXCEPTION[0], EXCEPTION[1], r"管理画面の A\|B 列で照合できる", "[Ops-A](approvals.md)")
        self.assert_release(self.finish(self.document(["公開可"], checks, [valid])), "公開可", pass_gate=True)

    def test_document_checker_reports_publication_even_when_other_required_fields_are_missing(self):
        for decision, expected in (("公開不可", "公開不可"), ("公開可", "保留"), ("候補", "保留")):
            with self.subTest(decision=decision):
                document = self.document([decision])
                content = document.read_text(encoding="utf-8").replace(
                    "| 対象バージョン・タグ | v1 配布資料 / run.log |", "| 対象バージョン・タグ | |"
                )
                document.write_text(content, encoding="utf-8")
                code, output = self.command("check_document.py", "release", document.name)
                self.assertEqual(code, 1, output)
                self.assertIn("対象バージョン・タグ", output)
                self.assertIn("文書の公開可否 " + expected, output)

    def test_extra_cells_in_authorization_tables_cannot_silently_discard_a_conflict(self):
        self.start()
        for recorded, malformed, expected in (
            ("| 利用可能な状態かの判定 | 公開可 |", "| 利用可能な状態かの判定 | 公開可 | 公開不可 |", "公開不可"),
            ("| 利用可能な状態かの判定 | 公開可 |",
             "| 利用可能な状態かの判定 | 公開可 |\n| **利用可能な状態かの判定** | 公開不可 |", "公開不可"),
            ("| 合格 | run.log | 対象外（確認を実施済み） |",
             "| 合格 | run.log | 対象外（確認を実施済み） | 不合格 |", "保留"),
            ("| 合格 | run.log | 対象外（確認を実施済み） |",
             "| 合格 | run.log | 対象外（確認を実施済み） |\n|", "保留"),
        ):
            with self.subTest(recorded=recorded):
                document = self.document(["公開可"])
                content = document.read_text(encoding="utf-8").replace(recorded, malformed)
                document.write_text(content, encoding="utf-8")
                self.assert_release(self.finish(document), expected)
                code, output = self.command("check_document.py", "release", document.name)
                self.assertEqual(code, 1, output)
                self.assertIn("文書の公開可否 " + expected, output)

    def test_legacy_release_status_preserves_the_historical_pass_and_requires_reconfirmation(self):
        self.start()
        self.assert_release(self.finish(self.document(["公開可"])), "公開可", pass_gate=True)
        path = self.project / ".compass/records/phase-gates.sqlite3"
        with closing(sqlite3.connect(path)) as database:
            (value,) = database.execute("SELECT value FROM phase_gates WHERE phase='release'").fetchone()
            legacy = json.loads(value)
            del legacy["release_review"], legacy["publication"]
            database.execute("UPDATE phase_gates SET value=? WHERE phase='release'", (json.dumps(legacy),))
            database.commit()
        code, output = self.gate("status")
        self.assertEqual(code, 0, output)
        self.assertIn("旧記録の工程判定は通過", output)
        self.assertIn("公開可否 保留", output)
        with closing(sqlite3.connect(path)) as database:
            (value,) = database.execute("SELECT value FROM phase_gates WHERE phase='release'").fetchone()
            self.assertEqual(json.loads(value), legacy)

    def test_changed_evidence_invalidates_positive_release_status(self):
        self.start()
        document = self.document(["公開可"])
        self.assert_release(self.finish(document), "公開可", pass_gate=True)
        self.evidence.write_text("署名が失効した。", encoding="utf-8")
        code, status = self.gate("status")
        self.assertEqual(code, 0, status)
        self.assertIn("保留", status)
        self.assertNotIn("公開可否 公開可", status)

    def test_document_decision_reports_blockers_even_when_a_table_is_malformed(self):
        # The gate also checks document structure. Its release decision must still
        # preserve an explicit denial or report missing final evidence in its own right.
        pending = self.document(["公開可"], name="no-log.md")
        content = pending.read_text(encoding="utf-8").replace("| 合格 | run.log |", "| 合格 | |")
        pending.write_text(content, encoding="utf-8")
        denied = self.document(["公開可"], name="conflict.md")
        content = denied.read_text(encoding="utf-8").replace(
            "| 利用可能な状態かの判定 | 公開可 |",
            "| 利用可能な状態かの判定 | 公開可 |\n\n| 記録項目 | 内容 |\n"
            "| --- | --- |\n| 利用可能な状態かの判定 | 公開可 / 公開不可 |",
        )
        denied.write_text(content, encoding="utf-8")
        ambiguous = self.document(["公開可"], checks=[("通知の受信", "不合格")],
                                  exceptions=[EXCEPTION], name="ambiguous.md")
        content = ambiguous.read_text(encoding="utf-8").replace(
            "## " + EXCEPTIONS, "## " + EXCEPTIONS + "\n\n対象外（今回の例外承認は撤回）"
        )
        ambiguous.write_text(content, encoding="utf-8")
        good = self.document(["利用可能"], name="confirmed.md")
        probe = (
            "import json, sys\nfrom pathlib import Path\nsys.path.insert(0, sys.argv[1])\n"
            "from check_document import read_sections, release_publication, visible_text\n"
            "assert visible_text('<!--x-->**ReqA** [Ops-B](approval.md)<br>`CodeC`\\nNext') "
            "== 'ReqA Ops-B\\nCodeC\\nNext'\n"
            "print(json.dumps([release_publication(read_sections(Path(p))) for p in sys.argv[2:]]))"
        )
        result = subprocess.run(["uv", "run", "--with", "markdown-it-py==4.0.0", "python", "-B", "-c",
                                 probe, str(SCRIPTS), str(pending), str(denied), str(ambiguous), str(good)],
                                cwd=self.project, env=self.env, capture_output=True, encoding="utf-8", timeout=45)
        self.assertEqual(result.returncode, 0, result.stderr)
        for (verdict, blockers), expected in zip(json.loads(result.stdout), ("保留", "公開不可", "公開不可", "公開可")):
            with self.subTest(expected=expected, blockers=blockers):
                self.assertEqual(verdict, expected)
                self.assertEqual(bool(blockers), expected != "公開可")
