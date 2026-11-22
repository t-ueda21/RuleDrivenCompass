"""System acceptance decisions through the same CLI used by a project."""

import json
import sqlite3
import sys
import unittest

import test_external_readiness as external
import test_first_results as trials


SYSTEM = "system-testing"
SCOPE = "対象範囲の判定（必須）"
BASIS = "判定根拠（必須）"
OUTCOMES = ["新規登録は201", "重複登録は409", "実接続の応答は500ms以内 EXT-1[live]"]
OBSERVED = ["HTTP 201（登録1件）", "HTTP 409（登録1件）", "HTTP往復 184ms"]


def bullets(items):
    return "<br>".join("- " + item for item in items)


def pairs(expected, actual):
    return "\n".join(f"{key} → {value}" for key, value in zip(expected, actual))


class AcceptanceObservationTests(unittest.TestCase):
    def setUp(self):
        self.project = trials.FirstResultTests()
        self.project.setUp()
        self.addCleanup(self.project.doCleanups)
        self.root = self.project.root
        self.doc = self.root / (SYSTEM + ".md")

    def prepare(self, cases=None, source=OUTCOMES, basis=None, mode="production", live=False, custom=False):
        cases = cases or {"C1": list(source)}
        self.cases = cases
        heading, column = (("仮説と成功条件（試作必須）", "成功条件・閾値") if mode == "poc"
                           else ("受け入れ条件（本番必須）", "期待結果・合格基準"))
        (self.root / "spec.md").write_text(
            f"## {heading}\n\n| 条件 ID・項目名 | {column} |\n| --- | --- |\n"
            f"| T1 受付 | {bullets(source)} |\n", encoding="utf-8")
        if custom:
            (self.root / "spec.md").write_text("T1: " + "。".join(source) + "。\n", encoding="utf-8")
        self.project.document(SYSTEM, list(cases))
        text = self.doc.read_text(encoding="utf-8")
        for key, expected in cases.items():
            preconditions = "- 試験データ0件" + ("<br>- 外部準備 EXT-1[live]" if live else "")
            text = text.replace(f"| {key} | T1 | 在庫 | {trials.PRECONDITIONS} | {trials.STEPS} | {trials.EXPECTED} |",
                                f"| {key} | T1 | 受付 | {preconditions} | 1. 申請を登録する | {bullets(expected)} |")
        self.basis = bullets(source if basis is None else basis)
        self.doc.write_text(text.replace(f"| T1 | 在庫 | {trials.EXPECTED} | spec.md |",
                                         f"| T1 受付 | 予約 | {self.basis} | spec.md |", 1), encoding="utf-8")
        if live:
            fixture = external.ExternalReadinessTests()
            fixture.root, fixture.inventory, fixture.proof = self.root, self.root / "ready.json", self.root / "ready.log"
            fixture.proof.write_text("QA connection fixture available", encoding="utf-8")
            fixture.review(fixture.resource(phase=SYSTEM))
            fixture.start(SYSTEM)
        else:
            self.project.call("start", "--phase", SYSTEM, "--scope", SYSTEM, "--mode", mode,
                              "--input-evidence", "spec.md", "--target-id", "T1")
        self.project.plan(self.doc)

    def manual(self, case, actual, env="mock", verdict="合格"):
        run = self.project.begin(case, SYSTEM, extra=("--environment", env))
        (self.root / "run.log").write_text(actual, encoding="utf-8")
        return run, self.project.result(run, verdict, actual)[1]

    def report(self):
        return trials.sections(self.project.report(SYSTEM))

    def scope(self):
        report = self.report()
        self.assertIn(SCOPE, report, "総合試験の既存の対象範囲の判定に観測範囲を転記できる")
        return trials.table_records(report[SCOPE])[0]

    def submit(self, scope_override=None):
        sections = trials.sections(self.doc.read_text(encoding="utf-8"))
        report = self.report()
        for heading in (*trials.GENERATED, SCOPE):
            if heading in report:
                sections[heading] = report[heading]
        if scope_override:
            sections[SCOPE] = "\n".join(line for line in sections[SCOPE].splitlines() if line.startswith("|"))
            sections[SCOPE] = "\n".join([*sections[SCOPE].splitlines()[:2], scope_override])
        self.doc.write_text("# 総合試験書\n" + "".join(f"\n## {heading}\n\n{body.strip()}\n"
                                                       for heading, body in sections.items()), encoding="utf-8")

    def test_partial_manual_claim_retains_first_observation_and_cannot_be_rejudged_as_pass(self):
        self.prepare()
        run, output = self.manual("C1", pairs(OUTCOMES[:1], OBSERVED[:1]))
        self.assertIn("当初判定 判定不能", output)
        row = self.scope()
        self.assertEqual(row["判定"], "判定不能")
        self.assertIn(OBSERVED[0], row["確認できた範囲"])
        self.assertIn("mock", row["確認できた範囲"])
        for key in OUTCOMES[1:]:
            self.assertIn(key, row["未確認の範囲・影響（該当時）"])
        self.project.call("test-rejudge", "--run-id", run, "--outcome", "合格", "--reason", "一項目は一致",
                          "--version", "v1", expected=1)
        self.assertIn(f"| C1 | {run} | 判定不能 | {run} | 判定不能 |", self.project.report(SYSTEM))

    def test_unlabeled_observation_is_visible_without_assigning_it_to_the_first_expected_item(self):
        self.prepare()
        self.manual("C1", "HTTP 201")
        row = self.scope()
        self.assertIn("項目未特定", row["確認できた範囲"])
        self.assertIn("HTTP 201", row["確認できた範囲"])
        for label in OUTCOMES:
            self.assertIn(label, row["未確認の範囲・影響（該当時）"])

    def test_automatic_exit_or_wrong_outcomes_cannot_prove_a_case(self):
        self.prepare({"C1": OUTCOMES, "C2": OUTCOMES, "C3": OUTCOMES})
        script = self.root / "observe.py"
        script.write_text("""\
import json, os, sqlite3, sys
db = sqlite3.connect(':memory:')
db.execute('CREATE TABLE requests (id INTEGER PRIMARY KEY)')
def register():
    try:
        db.execute('INSERT INTO requests VALUES (1)')
    except sqlite3.IntegrityError:
        return 409
    return 201
first, again = register(), register()
assert first == 201 and again == 409
def observe(key, value):
    message = dict(run=os.environ['RDC_RUN_ID'], case=os.environ['RDC_CASE_ID'], expected=key, actual=value)
    print('RDC-OBSERVATION ' + json.dumps(message))
if sys.argv[1] != 'C1':
    observe('新規登録は201', 'HTTP ' + str(first))
    observe('重複登録は409', 'HTTP ' + str(again))
    observe('別の条件' if sys.argv[1] == 'C2' else '実接続の応答は500ms以内 EXT-1[live]', '未測定')
""", encoding="utf-8")
        for case in self.cases:
            with self.subTest(case=case):
                output = self.project.call("test-run", "--phase", SYSTEM, "--case-id", case,
                                           "--version", "v1", "--environment", "mock", "--", sys.executable,
                                           script.name, case, expected=1)[1]
                self.assertIn("判定不能", output)
        row = self.scope()
        self.assertIn("HTTP 409", row["確認できた範囲"])
        self.assertIn(OUTCOMES[2], row["未確認の範囲・影響（該当時）"])

    def test_source_items_missing_from_both_case_and_basis_block_whole_condition_at_finish(self):
        self.prepare({"C1": OUTCOMES[:1]}, basis=OUTCOMES[:1], mode="poc")
        run, output = self.manual("C1", OBSERVED[0])
        self.assertIn("当初判定 合格", output)  # The individual case has one expectation.
        self.submit(f"| T1 | C1 / {run} | 合格 | HTTP 201 | 該当なし（確認済み） |")
        decision = self.project.finish(SYSTEM, expected=1)[1]
        self.assertIn(OUTCOMES[1], decision)
        self.assertIn(OUTCOMES[2], decision)

    def test_all_items_can_be_proved_across_cases_and_a_single_file(self):
        expected = [*OUTCOMES[:2], "試験環境の応答は500ms以内"]
        self.prepare({"C1": expected[:2], "C2": expected[2:]}, source=expected)
        first, _ = self.manual("C1", pairs(OUTCOMES[:2], OBSERVED[:2]))
        last, _ = self.manual("C2", OBSERVED[2], "sandbox")
        row = self.scope()
        self.assertEqual(row["判定"], "合格")
        for text in [*OBSERVED, "mock", "sandbox"]:
            self.assertIn(text, row["確認できた範囲"])
        self.submit(f"| T1 | C1 / {first} | 合格 | HTTP 201 | 該当なし（全件確認） |")
        self.assertIn("T1", self.project.finish(SYSTEM, expected=1)[1])
        self.submit()
        self.project.finish(SYSTEM)
        self.assertIn(last, row["対応するケース・実行 ID"])

    def test_one_executable_and_log_prove_all_reviewed_items_from_a_custom_source(self):
        labels = ["登録数は1件以上", "同じ申請を繰り返した後の件数は1件以下"]
        self.prepare(source=labels, custom=True)
        script = self.root / "check.py"
        script.write_text("""
import json, os, sqlite3
db = sqlite3.connect(':memory:')
db.execute('CREATE TABLE request(id INTEGER PRIMARY KEY)')
def count():
    db.execute('INSERT OR IGNORE INTO request VALUES (17)')
    return db.execute('SELECT count(*) FROM request').fetchone()[0]
first, repeated = count(), count()
assert first >= 1 and repeated <= 1
for key, value in zip(""" + repr(labels) + """, [first, repeated]):
    print('RDC-OBSERVATION ' + json.dumps(dict(run=os.environ['RDC_RUN_ID'], case=os.environ['RDC_CASE_ID'],
                                               expected=key, actual=f'観測{value}件')))
""", encoding="utf-8")
        self.project.call("test-run", "--phase", SYSTEM, "--case-id", "C1", "--version", "v1",
                          "--", sys.executable, script.name)
        row = self.scope()
        self.assertEqual((row["判定"], row["対応するケース・実行 ID"]), ("合格", "C1 / RUN-000001"))
        for label in labels:
            self.assertIn(label + " → 観測1件", row["確認できた範囲"])
        self.submit()
        self.project.finish(SYSTEM)

    def test_single_observation_marker_covers_one_expectation_but_generic_exit_does_not(self):
        self.prepare({"C1": ["受付画面を表示"]}, source=["利用者に受付画面が表示される"])
        args = ("test-run", "--phase", SYSTEM, "--version", "v1", "--case-id", "C1")
        self.project.call(*args, "--", sys.executable, "-c", "pass", expected=1)
        (self.root / "response.xhtml").write_text("<html><h1>受付</h1></html>", encoding="utf-8")
        script = ("import json,os,xml.etree.ElementTree as ET;"
                  "value=ET.parse('response.xhtml').findtext('h1');assert value=='受付';"
                  "print('RDC-OBSERVATION '+json.dumps(dict(run=os.environ['RDC_RUN_ID'],"
                  "case=os.environ['RDC_CASE_ID'], actual='画面の見出し '+value)))")
        self.project.call(*args, "--reason", "応答の見出しも記録", "--", sys.executable, "-c", script)
        row = self.scope()
        self.assertIn("画面の見出し 受付", row["確認できた範囲"])
        self.assertEqual(row["判定"], "合格")

    def test_mock_measurement_cannot_establish_required_live_observation(self):
        self.prepare()
        _, output = self.manual("C1", pairs(OUTCOMES, OBSERVED), "mock")
        self.assertIn("当初判定 判定不能", output)
        row = self.scope()
        self.assertIn("mock", row["確認できた範囲"])
        self.assertIn("HTTP 409", row["確認できた範囲"])
        self.assertIn("EXT-1[live]", row["未確認の範囲・影響（該当時）"])

    def test_declaring_live_alone_cannot_turn_a_local_return_value_into_a_live_observation(self):
        self.prepare(source=["受付は201"])
        _, output = self.manual("C1", "HTTP 201", env="live")
        self.assertIn("当初判定 判定不能", output)
        row = self.scope()
        self.assertIn("外部証跡未確認", row["確認できた範囲"])
        self.assertIn("受付は201", row["未確認の範囲・影響（該当時）"])

    def test_contradictory_http_and_threshold_measurements_are_failures_and_stay_in_history(self):
        expected = [*OUTCOMES[:2], "往復は500ms以内", "残数は2件以上"]
        self.prepare(source=expected)
        values = ["HTTP 500", "HTTP 201", "実測0.8秒", "実測1件"]
        run, output = self.manual("C1", pairs(expected, values))
        self.assertIn("当初判定 不合格", output)
        row = self.scope()
        self.assertEqual(row["判定"], "不合格")
        for value in values:
            self.assertIn(value, row["確認できた範囲"])
        self.assertIn("該当なし", row["未確認の範囲・影響（該当時）"])
        self.project.call("test-rejudge", "--run-id", run, "--version", "v1", "--outcome", "合格",
                          "--reason", "入力した合格を再申告", expected=1)

    def test_threshold_in_single_upstream_condition_requires_a_measurement_in_a_compatible_unit(self):
        self.prepare({"C1": ["予約を登録できる"]}, source=["受理まで500ms以内"], basis=["予約を登録できる"])
        self.manual("C1", "HTTP 201")
        row = self.scope()
        self.assertEqual(row["判定"], "判定不能")
        self.assertIn("500ms以内", row["未確認の範囲・影響（該当時）"])

    def test_unmeasured_phrases_do_not_become_positive_evidence(self):
        cases = {"K1": ["往復は500ms以内"], "K2": ["往復は500ms以内"], "K3": ["往復は500ms以内"]}
        self.prepare(cases, source=["往復は500ms以内"])
        for case, value in zip(cases, ["応答時間：未測定", "今回は未測定です", "期待どおり"]):
            with self.subTest(case=case):
                self.assertIn("当初判定 判定不能", self.manual(case, value)[1])

    def test_rejudge_can_cite_two_measurements_in_the_same_unchanged_log(self):
        self.prepare(source=OUTCOMES[:2])
        run = self.project.begin("C1", SYSTEM)
        (self.root / "run.log").write_text("POST request: HTTP 201\nRepeated request: HTTP 409\n", encoding="utf-8")
        self.project.result(run, "判定不能", "確認したのは作成応答だけ")
        args = ("test-rejudge", "--run-id", run, "--version", "v1", "--outcome", "合格", "--reason")
        self.project.call(*args, pairs(OUTCOMES[:2], ["POST request: HTTP 201", "Repeated request: HTTP 418"]),
                          expected=1)
        self.project.call(*args, pairs(OUTCOMES[:2], ["POST request: HTTP 201", "Repeated request: HTTP 409"]))
        row = self.scope()
        self.assertEqual(row["判定"], "合格")
        self.assertIn("Repeated request: HTTP 409", row["確認できた範囲"])
        self.assertIn(f"| C1 | {run} | 判定不能 | {run} | 合格 | 再判定 |", self.project.report(SYSTEM))

    def test_mixed_environments_bind_each_measurement_to_its_own_environment(self):
        label = OUTCOMES[2]
        self.prepare(source=[OUTCOMES[0], label], live=True)
        for environment, verdict in (("mock", "判定不能"), (None, "判定不能"), ("live", "合格")):
            extra = ("--environment", "live", "--environment", "mock")
            if environment != "mock":
                extra += ("--reason", "接続先と計測値を照合")
            run = self.project.begin("C1", SYSTEM, extra=extra)
            origin = dict(run=run, case="C1")
            values = [
                "RDC-EXTERNAL " + json.dumps(dict(origin, resource="EXT-1", environment="live",
                                                  observation="QA request 42 returned HTTP 200")),
                "RDC-OBSERVATION " + json.dumps(dict(origin, expected=OUTCOMES[0], actual="HTTP 201", environment="mock")),
                "RDC-OBSERVATION " + json.dumps(dict(origin, expected=label, actual="184ms",
                                                     **({"environment": environment} if environment else {}))),
            ]
            (self.root / "run.log").write_text("\n".join(values), encoding="utf-8")
            self.assertIn("当初判定 " + verdict, self.project.result(run, actual="受付と計測のログを採取")[1])
            row = self.scope()
            self.assertEqual(row["判定"], verdict)
            self.assertIn("HTTP 201（mock", row["確認できた範囲"])
            self.assertIn("184ms（" + (environment or "環境未特定"), row["確認できた範囲"])
            if verdict == "判定不能":
                self.assertIn(label, row["未確認の範囲・影響（該当時）"])

    def test_old_immutable_generic_pass_is_preserved_but_does_not_authorize_a_new_finish(self):
        self.prepare()
        run = self.project.begin("C1", SYSTEM)
        self.project.result(run, "合格", pairs(OUTCOMES, OBSERVED))
        # Recreate the earlier release's stored result at its historical schema boundary.
        with sqlite3.connect(self.root / ".compass/records/phase-gates.sqlite3") as db:
            db.execute("DROP TRIGGER test_results_no_UPDATE")
            number = int(run.split("-")[1])
            data = json.loads(db.execute("SELECT data FROM test_results WHERE run=?", (number,)).fetchone()[0])
            data = {k: data[k] for k in ("at", "reported", "source", "log", "hash", "drift", "requires_rerun",
                                          "disposition_required")}
            data.update(outcome="合格", actual="HTTP 201")
            db.execute("UPDATE test_results SET data=? WHERE run=?", (json.dumps(data), number))
        self.submit(f"| T1 | C1 / {run} | 合格 | HTTP 201 | 該当なし（確認済み） |")
        result = self.project.finish(SYSTEM, expected=1)[1]
        self.assertIn(OUTCOMES[1], result)
        self.assertIn(f"| C1 | {run} | 合格 | {run} | 合格 |", self.project.report(SYSTEM))
