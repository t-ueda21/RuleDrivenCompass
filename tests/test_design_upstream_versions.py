"""Downstream trials must use the approved versions of linked figures and database designs."""

import shutil
import unittest

import test_first_results as history


class DesignUpstreamVersionsTests(unittest.TestCase):
    def setUp(self):
        self.trials = history.FirstResultTests("runTest")
        self.trials.setUp()
        self.addCleanup(self.trials.doCleanups)
        self.docs = self.trials.root / "docs"
        shutil.copytree(history.ROOT / "tests/fixtures/decision_workflow", self.docs)

    def owner(self, name, target):
        path = self.docs / (name + ".md")
        path.write_text(path.read_text(encoding="utf-8").replace(target, "T1"), encoding="utf-8")
        return path

    def start_test(self, phase, scope, *inputs, target="T1", expected=0):
        return self.trials.call("start", "--mode", "production", "--scope", scope, "--phase", phase,
                                "--target-id", target, *inputs, expected=expected)[1]

    def run_case(self, phase, reason=""):
        if not reason:
            self.trials.plan(self.trials.document(phase, ["C1"]))
        options = ("--reason", reason) if reason else ()
        run = self.trials.begin("C1", phase=phase, extra=options)
        self.trials.result(run)
        self.trials.document(phase, ["C1"], history.sections(self.trials.report(phase)), run)
        self.trials.finish(phase)
        return run

    def test_reapproved_basic_design_requires_a_new_trial_only_for_its_design_inputs(self):
        phase = history.PHASE
        scope = "basic-design," + phase
        source = self.owner("basic-design", "IF-01")
        proof = self.trials.root / "review.txt"
        proof.write_text("Reviewed the booking contract.", encoding="utf-8")
        approve = ("finish", "--phase", "basic-design", "--document", source, "--evidence", proof,
                   "--review", "confirmed")
        self.trials.call("start", "--mode", "production", "--scope", scope, "--phase", "basic-design")
        self.trials.call(*approve)
        self.start_test(phase, scope)
        first = self.run_case(phase)

        proof.write_text("Reviewed the same booking contract again.", encoding="utf-8")
        self.trials.call(*approve)
        self.start_test(phase, scope)
        self.trials.finish(phase)

        figure = self.docs / "figures/booking-flow.mmd"
        text = figure.read_text(encoding="utf-8")
        figure.write_text(text + "\n    D --> N[受付メールを送信]\n", encoding="utf-8")
        self.trials.call(*approve)
        self.start_test(phase, scope)
        self.assertIn("再試験", self.trials.finish(phase, expected=1)[1])
        last = self.run_case(phase, "変更された予約フローを確認")
        self.assertIn(f"| C1 | {first} | 合格 | {last} | 合格 | 再試験 |", self.trials.report(phase))

    def test_standalone_detailed_design_follows_the_annex_and_its_nested_model(self):
        source = self.owner("detailed-design", "D-07")
        phase = "unit-testing"
        inputs = ("--input-evidence", source)
        annex = self.docs / "database-design.md"
        with annex.open("a", encoding="utf-8") as stream:
            stream.write("\nANNEX-ID: このIDは詳細設計書に宣言していない。\n")
        self.assertIn("ANNEX-ID", self.start_test(phase, phase, *inputs, target="ANNEX-ID", expected=1))
        self.start_test(phase, phase, *inputs)
        first = self.run_case(phase)
        nested = self.docs / "figures/booking-model.mmd"
        before = nested.read_bytes()
        nested.unlink()
        self.assertIn("booking-model.mmd", self.trials.call("status")[1])
        self.assertIn("booking-model.mmd", self.start_test(phase, phase, *inputs, expected=1))
        nested.write_bytes(before + b"\n%% v2\n")
        self.start_test(phase, phase, *inputs)
        self.assertIn("再試験", self.trials.finish(phase, expected=1)[1])
        self.run_case(phase, "DBモデル第2版を確認")
        with annex.open("a", encoding="utf-8") as stream:
            stream.write("\n予約の移行時は利用者にも通知する。\n")
        self.start_test(phase, phase, *inputs)
        self.assertIn("再試験", self.trials.finish(phase, expected=1)[1])
        last = self.run_case(phase, "DB設計付表の移行条件を確認")
        self.assertIn(f"| C1 | {first} | 合格 | {last} | 合格 | 再試験 |", self.trials.report(phase))

    def test_standalone_basic_design_checks_declared_figures_and_accepts_an_older_design(self):
        phase = history.PHASE
        source = self.owner("basic-design", "IF-01")
        figure = self.docs / "figures/booking-flow.mmd"
        figure.unlink()
        self.assertIn("booking-flow.mmd",
                      self.start_test(phase, phase, "--input-evidence", source, expected=1))
        text = source.read_text(encoding="utf-8")
        start = text.index("## 基本設計図の適用")
        end = text.index("## 設計の確認結果", start)
        source.write_text(text[:start] + text[end:], encoding="utf-8")
        self.start_test(phase, phase, "--input-evidence", source)
        self.run_case(phase)


if __name__ == "__main__":
    unittest.main()
