"""Exercise external-resource reviews and real-environment proof through the phase CLI."""

import json
import os
import sqlite3
import subprocess
import sys
import unittest
from contextlib import closing

import test_first_results as history


class ExternalReadinessTests(unittest.TestCase):
    def setUp(self):
        self.fixture = history.FirstResultTests("runTest")
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.root = self.fixture.root
        self.inventory = self.root / "readiness.json"
        self.proof = self.root / "connection.txt"
        self.proof.write_text("redacted: inventory read returned 200 for the QA tenant", encoding="utf-8")

    def cli(self, command, *args, work="W", expected=0):
        result = subprocess.run(
            ["uv", "run", str(history.GATE), command, "--work-id", work, *map(str, args)],
            cwd=self.root, env={**os.environ, "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"},
            capture_output=True, encoding="utf-8", timeout=30,
        )
        output = result.stdout + result.stderr
        self.assertEqual(result.returncode, expected, output)
        return output

    def start(self, phase, *args, work="W", expected=0):
        targets = ["--target-id", "T1", "--input-evidence", "spec.md"] if phase.endswith("-testing") else []
        return self.cli("start", "--mode", "production", "--phase", phase, "--scope", phase, *targets,
                        *args, work=work, expected=expected)

    def resource(self, **overrides):
        data = {
            "id": "EXT-1", "kind": "api-key", "target": "QA inventory tenant",
            "credential_ref": "env:QA_READ_TOKEN", "access": "inventory.read",
            "owner": "田中（契約管理）", "phase": history.PHASE, "by": "case", "subject": "C1",
            "required_environment": "live", "state": "ready", "observed_environment": "live",
            "checked_on": "2020-01-01", "evidence": self.proof.name,
        }
        data.update(overrides)
        return data

    def review(self, *resources, expected=0):
        self.inventory.write_text(json.dumps({"work_id": "W", "resources": resources},
                                             ensure_ascii=False), encoding="utf-8")
        return self.cli("readiness-review", "--inventory", self.inventory.name, "--reviewer", "佐藤",
                        expected=expected)

    def manual(self, case="C1", *args, expected=0):
        return self.fixture.begin(case, extra=args, expected=expected)

    def prepare(self):
        self.start(history.PHASE)
        self.fixture.plan()

    def observation(self, run, case="C1", environment="live"):
        marker = {"run": run, "case": case, "resource": "EXT-1", "environment": environment,
                  "observation": "QA tenant returned HTTP 200, request reference obs-17"}
        (self.root / "run.log").write_text("RDC-EXTERNAL " + json.dumps(marker) + "\n", encoding="utf-8")

    def test_new_implementation_and_standalone_testing_require_an_explicit_review(self):
        for phase in ("implementation", "unit-testing", history.PHASE, "system-testing"):
            with self.subTest(phase=phase):
                self.assertIn("外部", self.start(phase, work=phase, expected=1))
                self.assertIn("着手可", self.start(phase, "--no-external", work=phase))
                self.assertIn("対象なし", self.cli("status", work=phase))
                self.assertIn("着手可", self.start(phase, work=phase))
        self.assertIn("着手可", self.start("investigation", work="early-stage"))

    def test_missing_device_only_holds_its_task_and_finish(self):
        row = self.resource(phase="implementation", by="task", subject="mobile", kind="device",
                            required_environment="device", state="pending")
        self.review(row)
        self.assertIn("mobile", self.start("implementation"))
        self.assertIn("着手可", self.cli("readiness-check", "--phase", "implementation", "--task-id", "parser"))
        hold = self.cli("readiness-check", "--phase", "implementation", "--task-id", "mobile", expected=1)
        for value in ("EXT-1", "田中", "mobile"):
            self.assertIn(value, hold)
        self.assertIn("EXT-1", self.cli("finish", "--phase", "implementation", "--review", "confirmed", expected=1))
        self.assertIn("EXT-1", self.start("implementation", "--no-external", expected=1))
        self.assertIn("対象なし", self.start("implementation", "--no-external", work="other"))
        self.review(row, self.resource(id="EXT-2", phase="implementation", by="start", subject="", state="pending"))
        self.assertIn("EXT-2", self.start("implementation", expected=1))

    def test_inventory_accepts_only_references_and_rejects_unknown_secret_fields_without_echo(self):
        for row in (self.resource(credential_ref="synthetic@example.invalid"),
                    self.resource(password="synthetic@example.invalid"),
                    self.resource(credential_ref=""), self.resource(owner="")):
            output = self.review(row, expected=1)
            self.assertNotIn("synthetic@example.invalid", output)
        self.review(self.resource())
        self.assertIn("着手可", self.start(history.PHASE))

    def test_missing_preconditions_do_not_count_until_the_blocked_planned_case_is_attempted(self):
        self.review(self.resource(observed_environment="sandbox"))
        self.prepare()
        before = self.fixture.report()
        self.assertIn("| 初回 | 2 | 0 | 0 | 0 | 0 | 2 | 0 |", before)
        self.assertIn("sandbox", self.manual("C1", "--environment", "live", expected=1))
        self.assertIn("| 初回 | 2 | 0 | 0 | 0 | 0 | 2 | 0 |", self.fixture.report())
        local = self.manual("C2")
        self.fixture.result(local)
        blocked = self.manual("C1", "--blocked")
        self.fixture.result(blocked, "合格", expected=1)
        self.fixture.result(blocked, "実施不能", "QA tenant not available; only sandbox evidence")
        self.assertIn("| 初回 | 2 | 1 | 0 | 0 | 1 | 0 | 0 |", self.fixture.report())
        self.assertIn("EXT-1", self.fixture.finish(expected=1)[1])
        self.review(self.resource())
        self.fixture.defect("diagnose", blocked, "--category", "環境・依存先", "--cause", "QA tenant access missing",
                            "--evidence", str(self.proof))
        self.fixture.defect("fix", blocked, "--change", "QA tenant access activated", "--version", "v1",
                            "--evidence", str(self.proof))
        live = self.manual("C1", "--environment", "live", "--reason", "QA tenant access activated")
        self.observation(live)
        self.fixture.result(live)
        self.fixture.defect("resolve", blocked, "--retest", live)
        self.fixture.document(history.PHASE, ["C1", "C2"], history.sections(self.fixture.report()), live)
        self.fixture.finish()
        self.assertIn(f"| C1 | {blocked} | 実施不能 | {live} | 合格 | 再試験 |", self.fixture.report())

    def test_real_case_rejects_mock_and_requires_its_own_run_observation(self):
        self.review(self.resource())
        self.prepare()
        self.assertIn("live", self.manual("C1", "--environment", "mock", expected=1))
        first = self.manual("C1", "--environment", "live")
        self.observation("RUN-999999")
        self.assertIn("判定不能", self.fixture.result(first)[1])
        self.assertIn("RDC-EXTERNAL", self.fixture.report())
        self.fixture.result(self.manual("C2"))
        self.cli("test-rejudge", "--run-id", first, "--version", "v1", "--outcome", "合格",
                 "--reason", "same file", expected=1)
        retry = self.manual("C1", "--environment", "live", "--reason", "record actual QA read")
        self.observation(retry)
        self.fixture.result(retry)
        self.assertIn("live", self.fixture.report())

    def test_automated_real_case_requires_observation_even_on_zero_exit(self):
        self.review(self.resource())
        self.prepare()
        args = ["--phase", history.PHASE, "--case-id", "C1", "--version", "v1", "--environment", "live"]
        output = self.cli("test-run", *args, "--", sys.executable, "-c", "print('local success')", expected=1)
        self.assertIn("判定不能", output)
        self.fixture.result(self.manual("C2"))
        script = ("import os,json; print('RDC-EXTERNAL '+json.dumps(dict(run=os.environ['RDC_RUN_ID'],"
                  "case='C1',resource='EXT-1',environment='live',observation='QA replied HTTP 200; reference 47')))")
        output = self.cli("test-run", *args, "--reason", "capture redacted response", "--", sys.executable, "-c", script)
        self.assertIn("合格", output)

    def test_changed_evidence_and_revocation_require_another_real_trial(self):
        self.review(self.resource())
        self.prepare()
        run = self.manual("C1", "--environment", "live")
        self.observation(run)
        self.fixture.result(run)
        self.fixture.result(self.manual("C2"))
        self.fixture.document(history.PHASE, ["C1", "C2"], history.sections(self.fixture.report()), run)
        self.fixture.finish()
        self.proof.write_text("connection proof was replaced", encoding="utf-8")
        self.assertIn("EXT-1", self.cli("status"))
        self.assertIn("保留", self.cli("status"))
        self.review(self.resource(state="revoked"))
        self.assertIn("revoked", self.cli("status"))
        self.review(self.resource())
        self.start(history.PHASE)
        self.assertIn("再試験", self.fixture.finish(expected=1)[1])

    def test_expiry_midrun_and_unknown_case_cannot_pass(self):
        self.review(self.resource())
        self.prepare()
        run = self.manual("C1", "--environment", "live")
        self.review(self.resource(valid_until="2020-02-01"))
        self.observation(run)
        self.assertIn("判定不能", self.fixture.result(run)[1])
        self.review(self.resource(), self.resource(id="EXT-2", subject="unplanned-case"))
        self.assertIn("unplanned-case", self.fixture.finish(expected=1)[1])

    def test_legacy_gate_remains_readable_without_inventing_a_review(self):
        db = self.root / ".compass/records/phase-gates.sqlite3"
        db.parent.mkdir(parents=True)
        with closing(sqlite3.connect(db)) as conn, conn:
            conn.execute("CREATE TABLE phase_gates(work_id TEXT, phase TEXT, value TEXT, PRIMARY KEY(work_id, phase))")
            old = {"mode": "production", "scope": ["implementation"], "targets": [],
                   "inputs": {}, "status": "通過"}
            conn.execute("INSERT INTO phase_gates VALUES (?,?,?)", ("W", "implementation", json.dumps(old)))
        status = self.cli("status")
        self.assertIn("implementation 通過", status)
        self.assertIn("旧記録", status)
        self.assertIn("外部", self.start("implementation", expected=1))

    def test_indeterminate_trial_cannot_be_rejudged_as_real_without_an_observation(self):
        self.review(self.resource())
        self.prepare()
        first = self.manual("C1", "--environment", "live")
        self.fixture.result(first, "判定不能", "operation returned no observable result")
        self.fixture.result(self.manual("C2"))
        output = self.cli("test-rejudge", "--run-id", first, "--version", "v1", "--outcome", "合格",
                          "--reason", "reviewed the original file", expected=1)
        self.assertIn("RDC-EXTERNAL", output)

    def test_unreviewed_status_identifies_the_next_action_and_early_status_lists_registered_resources(self):
        self.start("implementation", work="new", expected=1)
        status = self.cli("status", work="new")
        self.assertIn("readiness-review", status)
        self.assertNotIn("旧記録", status)
        self.review(self.resource())
        status = self.cli("status")
        self.assertIn("EXT-1", status)
        self.assertIn("佐藤", status)

    def test_changed_phase_entry_requires_restart_before_dependent_task_but_unrelated_edits_do_not(self):
        admission = self.resource(phase="implementation", by="start", subject="")
        self.review(admission)
        self.start("implementation")
        self.review(admission, self.resource(id="EXT-2", state="pending"))
        self.assertIn("着手可", self.cli("readiness-check", "--phase", "implementation", "--task-id", "mobile"))
        self.review({**admission, "checked_on": "2021-01-01"}, self.resource(id="EXT-2", state="pending"))
        self.assertIn("start", self.cli("readiness-check", "--phase", "implementation", "--task-id", "mobile", expected=1))

    def test_review_rejects_login_values_and_empty_connection_evidence(self):
        for field in ("target", "access", "owner"):
            output = self.review(self.resource(**{field: "user@example.invalid"}), expected=1)
            self.assertNotIn("user@example.invalid", output)
        self.proof.write_bytes(b"")
        self.assertIn("証跡", self.review(self.resource(), expected=1))

    def test_started_work_cannot_drop_or_reassign_its_required_real_environment(self):
        self.review(self.resource())
        self.prepare()
        for change in ({"required_environment": "mock", "observed_environment": "mock"},
                       {"subject": "C2"}, {"phase": "system-testing"}):
            self.assertIn("EXT-1", self.review(self.resource(**change), expected=1))

    def test_revocation_can_be_recorded_after_the_verification_file_disappears(self):
        self.review(self.resource())
        self.prepare()
        self.proof.unlink()
        self.review(self.resource(state="revoked"))
        self.assertIn("revoked", self.manual("C1", "--environment", "live", expected=1))
        self.fixture.result(self.manual("C2"))

    def test_upstream_handoff_requires_registered_resource_but_availability_is_due_later(self):
        phase = "requirements-definition"
        template = (history.ROOT / "tests/fixtures/decision_workflow/requirements.md").read_text(encoding="utf-8")
        doc = self.root / "requirements.md"
        doc.write_text(template.replace("12月10日10:00に受取予定", "外部準備 EXT-1 を利用する"), encoding="utf-8")
        self.start(phase)
        args = ["--phase", phase, "--review", "confirmed", "--document", doc.name, "--evidence", doc.name]
        self.assertIn("EXT-1", self.cli("finish", *args, expected=1))
        self.review(self.resource(state="pending"))
        self.assertIn("通過", self.cli("finish", *args))
        self.review()
        self.assertIn("EXT-1", self.cli("status"))
        self.assertIn("保留", self.cli("status"))

    def test_declared_test_precondition_cannot_be_erased_by_a_no_external_entry(self):
        self.start(history.PHASE, "--no-external")
        text = self.fixture.doc.read_text(encoding="utf-8")
        self.fixture.doc.write_text(text.replace(history.PRECONDITIONS,
                                                 history.PRECONDITIONS + "<br>- 外部準備 EXT-1", 1),
                                    encoding="utf-8")
        self.assertIn("EXT-1", self.fixture.plan(expected=1)[1])
        self.review(self.resource(state="pending"))
        self.fixture.plan()

    def test_plain_resource_in_legacy_plan_blocks_mock_begin_run_and_finish(self):
        self.start(history.PHASE, "--no-external")
        self.start(history.PHASE, "--no-external", work="fixture-source")
        self.cli("test-plan", "--version", "v1", "--baseline", "build.txt",
                 "--document", self.fixture.doc.name, work="fixture-source")
        doc = self.fixture.doc
        precondition = history.PRECONDITIONS + "<br>- EXT-1 [live] 指定テナントで確認する"
        doc.write_text(doc.read_text(encoding="utf-8").replace(history.PRECONDITIONS, precondition, 1), encoding="utf-8")
        with closing(sqlite3.connect(self.root / ".compass/records/phase-gates.sqlite3")) as conn, conn:
            saved = json.loads(conn.execute("SELECT data FROM test_plans WHERE work_id='fixture-source'").fetchone()[0])
            saved["cases"]["C1"]["fields"]["前提"] = precondition
            conn.execute("INSERT INTO test_plans VALUES (?,?,?)", ("W", history.PHASE, json.dumps(saved, ensure_ascii=False)))
        self.assertIn("EXT-1", self.manual("C1", "--environment", "mock", expected=1))
        self.assertIn("EXT-1", self.cli("test-run", "--phase", history.PHASE, "--case-id", "C1",
                      "--version", "v1", "--environment", "mock", "--", sys.executable, "-c", "pass", expected=1))
        self.assertIn("EXT-1", self.fixture.finish(expected=1)[1])
        self.assertIn("| 初回 | 2 | 0 | 0 | 0 | 0 | 2 | 0 |", self.fixture.report())

    def test_precondition_environment_and_resource_must_match_that_case_but_code_examples_are_ignored(self):
        self.review(self.resource(required_environment="sandbox", observed_environment="sandbox"))
        self.start(history.PHASE)
        doc = self.fixture.doc
        initial = doc.read_text(encoding="utf-8")
        def put(added):
            doc.write_text(initial.replace(history.PRECONDITIONS, history.PRECONDITIONS + "<br>- " + added, 1),
                           encoding="utf-8")
        put("EXT-1 [live] 指定先に接続できる")
        self.assertIn("live", self.fixture.plan(expected=1)[1])
        put("接続サンプル `echo EXT-99` を参照し、EXT-1 [sandbox] を用意する")
        self.fixture.plan()

    def test_first_blocked_device_does_not_authorize_trial_on_a_different_device(self):
        device = self.resource(kind="device", target="QA device A", required_environment="device", state="pending")
        self.review(device)
        self.prepare()
        self.fixture.result(self.manual("C1", "--blocked"), "実施不能", "assigned device A is still on loan")
        self.fixture.result(self.manual("C2"))
        for change in ({"target": "QA device B"}, {"kind": "service"},
                       {"access": "inventory.write"}, {"credential_ref": "identity:unrelated-app"}):
            with self.subTest(change=change):
                self.assertIn("EXT-1", self.review({**device, **change, "state": "ready",
                                                    "observed_environment": "device"}, expected=1))
        self.assertIn("| 初回 | 2 | 1 | 0 | 0 | 1 | 0 | 0 |", self.fixture.report())


if __name__ == "__main__":
    unittest.main()
