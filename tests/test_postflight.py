import contextlib
import hashlib
import importlib.util
import io
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
PLUGIN = ROOT / "plugins/compass"
FRAMEWORK = PLUGIN / "skills/compass-setup/assets/compass"
RUNNER = FRAMEWORK / "workflow/scripts/run_codex.py"
HOOK = PLUGIN / "hooks/check_postflight.py"
NEXT = "次に推奨する作業"
NONE = "追加作業なし"
FIELDS = ["作業結果", "実施した検証と結果", "未実施の検証と理由", "未確認事項", NEXT]


def finished(**changes):
    return dict({"status": "完了", "result": "在庫表を更新した。", "verification": "対象の3行を照合した。",
                 "unperformed": "なし", "unknowns": "なし", "next_action": NONE}, **changes)


def ledger(project):
    path = project / ".compass/records/issue-log.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("""# 課題管理表

## 課題一覧

| 課題 ID | 作業 ID | 状態 | 確認事項 | 判断区分 | 決定責任者 | 回答・決定内容 | 反映先 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| Q-072 | stock | 対応待ち | 発送単位 | 顧客判断 | 物流責任者 | 箱単位 | 受注仕様書 |
| Q-073 | staff | 未照会 | 承認期限 | 顧客判断 | 人事責任者 | | |
| Q-074 | old | 完了 | 発行時刻 | 開発判断 | 開発担当 | 9時 | 帳票 |
""", encoding="utf-8")
    return path


class PostflightTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.temp = Path(temporary.name)
        self.project = self.temp / "案件 project"
        compass = self.project / ".compass"
        (compass / "workflow/postflight").mkdir(parents=True)
        (compass / "README.md").touch()
        (compass / "workflow/postflight/SKILL.md").touch()
        self.subdir = self.project / "src"
        self.subdir.mkdir()

    def hook(self, message, **changes):
        self.assertTrue(HOOK.is_file(), "Codex の同期 Stop フックがない")
        payload = dict({"hook_event_name": "Stop", "cwd": str(self.subdir), "stop_hook_active": False,
                        "last_assistant_message": message, "turn_id": "current"}, **changes)
        env = {**os.environ, "PLUGIN_ROOT": str(PLUGIN)}
        env.pop("RDC_POSTFLIGHT_WORK_ID", None)
        cmd = [sys.executable, "-I", "-B", str(HOOK)]
        result = subprocess.run(cmd, input=json.dumps(payload).encode(), capture_output=True, cwd=self.project, env=env)
        self.assertEqual(result.returncode, 0, result.stderr.decode("utf-8", errors="replace"))
        return json.loads(result.stdout)

    def test_stop_repairs_only_the_answer_once_and_only_in_rdc(self):
        blocked = self.hook("作業は完了した。")
        self.assertEqual(blocked["decision"], "block")
        for phrase in ("報告", "再実行", NEXT):
            self.assertIn(phrase, blocked["reason"])
        self.assertNotIn("decision", self.hook(None, stop_hook_active=True))
        self.assertNotIn("decision", self.hook(None, cwd=str(self.temp)))
        (self.subdir / ".git").touch()
        self.assertNotIn("decision", self.hook(None))

    def test_stop_recognizes_real_final_field_and_rejects_missing_or_duplicate_actions(self):
        self.assertNotIn("decision", self.hook("対象は2件だよ。\n\n**次に推奨する作業**　追加作業なし"))
        metadata = "\n<oai-mem-citation>\n<citation_entries>\nMEMORY.md:2-3|note=[scope]\n</citation_entries>\n</oai-mem-citation>"
        self.assertNotIn("decision", self.hook(f"対象は2件だよ。\n{NEXT}　{NONE}" + metadata))
        for text in ("単なる説明。", "```md\n次に推奨する作業　追加作業なし\n```",
                     "次に推奨する作業　確認する", "次に推奨する作業　追加作業なし。必要なら連絡する。",
                     "次に推奨する作業\n1. 発注書を印刷する\n2. 原価表を保存する",
                     "次に推奨する作業　出荷表を印刷する。\n次に推奨する作業　追加作業なし",
                     "作業結果　帳票を更新した。\n次に推奨する作業　追加作業なし",
                     "国内・海外のどちらを対象にする？\n次に推奨する作業　追加作業なし"):
            with self.subTest(text=text):
                self.assertEqual(self.hook(text).get("decision"), "block")

    def test_short_incomplete_reports_cannot_claim_no_action(self):
        for text in ("受注票作成の作業は保留だよ。", "受注票の更新に失敗した。", "回答待ち。"):
            with self.subTest(text=text):
                self.assertEqual(self.hook(f"{text}\n{NEXT}　{NONE}").get("decision"), "block")
        for vague in ("特になし", "不要です", "追加作業はありません", "N/A", "後で", "42"):
            with self.subTest(vague=vague):
                self.assertEqual(self.hook(f"確認したよ。\n{NEXT}　{vague}").get("decision"), "block")
        self.assertEqual(self.hook(f"実装作業は完了した。\n{NEXT}　{NONE}").get("decision"), "block")

    def test_open_decision_cannot_be_reported_done_or_asked_again(self):
        ledger(self.project)
        for action in (NONE, "顧客に Q-072 の発送単位を再確認する。"):
            blocked = self.hook(f"作業 ID　stock\n{NEXT}　{action}")
            self.assertEqual(blocked.get("decision"), "block")
            self.assertIn("Q-072", blocked["reason"])
            self.assertIn("反映", blocked["reason"])
            self.assertNotIn("Q-073", blocked["reason"])
        self.assertNotIn("decision", self.hook(f"受注仕様書に反映が必要。\n{NEXT}　開発側が Q-072 の決定を受注仕様書に反映する。"))
        self.assertNotIn("decision", self.hook(f"作業 ID　old\n{NEXT}　{NONE}"))
        self.assertNotIn("decision", self.hook(f"独立した相談への回答だよ。\n{NEXT}　{NONE}"))

    def test_unasked_customer_receives_the_question_in_the_same_reply(self):
        path = ledger(self.project)
        old = "担当者が Q-073「承認期限」の判断を人事責任者に依頼する。"
        answer = "人事責任者が Q-073 の承認期限を回答する。"
        for body, action in (("この後、承認期限を確認する。", old), ("承認期限は未確定。", answer),
                             ("Q-073　発送先はどこですか？", answer),
                             ("Q-073「承認期限は何日ですか？」と後で人事責任者に質問する。", answer)):
            with self.subTest(body=body):
                result = self.hook(f"作業 ID　staff\n{body}\n{NEXT}　{action}")
                self.assertEqual(result.get("decision"), "block", result)
                self.assertIn("承認期限", result["reason"])
        question = "Q-073　承認期限は申請日から何営業日にしますか？"
        self.assertEqual(self.hook(f"作業 ID　staff\n{question}\n{NEXT}　{answer}"), {})
        self.assertEqual(self.hook(f"作業 ID　staff\n{question}　決定後、期限の試験条件に反映するよ。\n{NEXT}　{answer}"), {})
        with path.open("a", encoding="utf-8") as source:
            source.write("| Q-075 | staff | 未照会 | 支払通貨 | 顧客判断 | 人事責任者 | | |\n")
        other_action = "人事責任者が Q-075 の支払通貨を回答する。"
        self.assertEqual(self.hook(f"作業 ID　staff\n{question}\n{NEXT}　{other_action}").get("decision"), "block")

    def test_terminal_report_exposes_unasked_question_and_keeps_a_valid_user_question(self):
        ledger(self.project)
        action = "人事責任者が Q-073 の承認期限を回答する。"
        code, text, _ = self.invoke(finished(), work="staff")
        self.assertNotEqual(code, 0)
        self.assertRegex(text.split(NEXT)[0], r"Q-073[^\n]*承認期限[^\n]*[？?]")
        question = "Q-073　承認期限は申請日から何営業日にしますか？"
        code, text, _ = self.invoke(finished(status="確認待ち", result=question, next_action=action), work="staff")
        self.assertEqual(code, 0, text)
        self.assertIn(question, text)

    def test_scope_in_current_user_request_cannot_be_replaced_by_assistant(self):
        ledger(self.project)
        transcript = self.temp / "turn.jsonl"
        records = [{"type": "turn_context", "payload": {"turn_id": "old-turn"}},
                   {"type": "event_msg", "payload": {"type": "user_message", "message": "Q-073の状況は？"}},
                   {"type": "turn_context", "payload": {"turn_id": "current"}},
                   {"type": "event_msg", "payload": {"type": "user_message", "message": "Q-072の反映状況は？"}}]
        transcript.write_text("\n".join(json.dumps(r) for r in records), encoding="utf-8")
        decision = self.hook(f"作業 ID　old\n{NEXT}　{NONE}", transcript_path=str(transcript))
        self.assertEqual(decision.get("decision"), "block")
        self.assertIn("Q-072", decision["reason"])
        self.assertNotIn("Q-073", decision["reason"])

    def test_codex_item_completed_user_message_preserves_scope(self):
        ledger(self.project)
        transcript = self.temp / "turn.jsonl"
        event = {"type": "event_msg", "payload": {"type": "item_completed", "turn_id": "current",
                 "item": {"type": "UserMessage", "content": [{"type": "text", "text": "Q-072 の状況を教えて"}]}}}
        transcript.write_text(json.dumps(event), encoding="utf-8")
        result = self.hook(f"作業 ID　old\n{NEXT}　{NONE}", transcript_path=str(transcript))
        self.assertEqual(result.get("decision"), "block")
        self.assertIn("Q-072", result["reason"])

    def test_plugin_command_uses_its_bundled_code_in_consumer_project(self):
        manifest = json.loads((PLUGIN / "plugin.json").read_bytes())
        config_path = manifest["extensions"]["com.openai"].get("hooks")
        self.assertEqual(config_path, "./hooks/codex.json")
        config = json.loads((PLUGIN / config_path).read_bytes())
        handler, = config["hooks"]["Stop"][0]["hooks"]
        self.assertFalse(handler.get("async", False))
        marker = self.temp / "project-script-ran"
        for p in ("report.py", ".compass/workflow/postflight/scripts/report.py",
                  ".compass/documents/scripts/issue_log.py"):
            source = self.project / p
            source.parent.mkdir(parents=True, exist_ok=True)
            source.write_text(f"from pathlib import Path\nPath({str(marker)!r}).touch()\n", encoding="utf-8")
        command = handler["commandWindows"] if os.name == "nt" else handler["command"]
        payload = {"hook_event_name": "Stop", "cwd": str(self.project), "last_assistant_message": "回答", "stop_hook_active": False}
        installed = self.temp / "導入済み plugin"
        shutil.copytree(PLUGIN, installed, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
        result = subprocess.run(command, shell=True, input=json.dumps(payload).encode(), capture_output=True,
                                cwd=self.project, env={**os.environ, "PLUGIN_ROOT": str(installed)})
        self.assertEqual(result.returncode, 0, result.stderr.decode(errors="replace"))
        self.assertEqual(json.loads(result.stdout)["decision"], "block")
        self.assertFalse(marker.exists())

    def invoke(self, report, *, exit_code=0, work="stock", prompt="在庫表を更新", missing_binary=False):
        self.assertTrue(RUNNER.is_file(), "一回実行と最終報告を管理する入口がない")
        spec = importlib.util.spec_from_file_location("rdc_codex_runner", RUNNER)
        runner = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(runner)
        fake = self.temp / "fake_codex.py"
        fake.write_text("""import json, os, sys
from pathlib import Path
args = sys.argv[1:]
assert args[0] == "exec" and args[-1] == "-"
assert Path(args[args.index("--output-schema") + 1]).is_file()
with Path(os.environ["CASES"]).open("a", encoding="utf-8") as f:
    f.write(json.dumps([args, sys.stdin.buffer.read().decode("utf-8"), os.environ.get("RDC_POSTFLIGHT_WORK_ID")]) + "\\n")
print("PRIVATE_UNVALIDATED_FINAL")
print("SENSITIVE_STDERR", file=sys.stderr)
if os.environ["HAS_REPORT"] == "yes":
    Path(args[args.index("--output-last-message") + 1]).write_bytes(Path(os.environ["REPORT"]).read_bytes())
raise SystemExit(int(os.environ["FAKE_EXIT"]))
""", encoding="utf-8")
        data = self.temp / "response"
        data.write_bytes(report.encode("utf-8") if isinstance(report, str) else json.dumps(report).encode())
        calls = self.temp / "calls"
        calls.unlink(missing_ok=True)
        env = {"CASES": str(calls), "FAKE_EXIT": str(exit_code), "HAS_REPORT": "yes" if report is not None else "no",
               "REPORT": str(data)}
        command = [str(self.temp / "missing-codex")] if missing_binary else [sys.executable, str(fake)]
        output = io.StringIO()
        with patch.dict(os.environ, env), patch.object(runner, "codex_command", return_value=command), contextlib.redirect_stdout(output):
            code = runner.main(["--project", str(self.project), "--work-id", work, "--", prompt])
        messages = [json.loads(line) for line in calls.read_text(encoding="utf-8").splitlines()] if calls.exists() else []
        text = output.getvalue()
        self.assertNotIn("PRIVATE_UNVALIDATED_FINAL", text)
        self.assertNotIn("SENSITIVE_STDERR", text)
        self.assertEqual(text.count(NEXT), 1, text)
        for field in FIELDS:
            self.assertIn(field, text)
        return code, text, messages

    def test_cli_validates_before_printing_and_passes_prompt_as_data_once(self):
        prompt = '--output-schema "wrong" & whoami'
        code, text, calls = self.invoke(finished(), prompt=prompt)
        self.assertEqual(code, 0, text)
        self.assertTrue(text.rstrip().endswith(NONE))
        args, stdin, scope = calls[0]
        self.assertNotIn(prompt, args)
        self.assertIn(prompt, stdin)
        self.assertEqual(scope, "stock")
        self.assertEqual(len(calls), 1)

    def test_cli_argument_error_has_a_terminal_report_and_cannot_override_the_output(self):
        target = self.temp / "do-not-create.json"
        command = [sys.executable, str(RUNNER), "--project", str(self.project), "--work-id", "test",
                   "--output-last-message", str(target), "--", "出力先を確認して"]
        result = subprocess.run(command, capture_output=True, encoding="utf-8", env={**os.environ, "PYTHONUTF8": "1"})
        self.assertNotEqual(result.returncode, 0)
        self.assertFalse(target.exists())
        self.assertTrue(all(field in result.stdout for field in FIELDS), result.stdout)
        self.assertEqual(result.stdout.count(NEXT), 1)

    def test_cli_rejects_invalid_output_without_replaying_or_exposing_it(self):
        for report, exit_code in [(None, 0), ("not json", 0), ({"result": "unreleased"}, 0),
                                  (finished(next_action="確認する"), 0),
                                  (finished(next_action="在庫を照合する。\n顧客に発送する。"), 0),
                                  (finished(status="保留"), 0), (finished(unknowns="承認者が未確定"), 0),
                                  (finished(result="unreleased"), 37)]:
            with self.subTest(report=report, exit_code=exit_code):
                code, text, calls = self.invoke(report, exit_code=exit_code)
                self.assertNotEqual(code, 0)
                self.assertNotIn("unreleased", text)
                self.assertNotIn(NONE, text)
                self.assertEqual(len(calls), 1)
        code, text, calls = self.invoke(None, missing_binary=True)
        self.assertNotEqual(code, 0)
        self.assertIn("Codex", text)
        self.assertIn("起動", text)
        self.assertEqual(calls, [])

    def test_cli_uses_only_the_explicit_ledger_scope_and_fails_closed_on_bad_ledger(self):
        path = ledger(self.project)
        code, text, calls = self.invoke(finished(), work="stock")
        self.assertNotEqual(code, 0)
        action = text.split(NEXT)[-1]
        for value in ("Q-072", "反映", "受注仕様書"):
            self.assertIn(value, action)
        self.assertNotIn("Q-073", text)
        self.assertEqual(len(calls), 1)
        code, text, _ = self.invoke(finished(), work="staff")
        self.assertNotEqual(code, 0)
        self.assertIn("Q-073", text)
        self.assertIn("人事責任者", text)
        code, text, _ = self.invoke(finished(), work="old")
        self.assertEqual(code, 0, text)
        path.write_text("資料が壊れている", encoding="utf-8")
        code, text, _ = self.invoke(finished())
        self.assertNotEqual(code, 0)
        self.assertIn("台帳", text)
        self.assertNotIn(NONE, text)

    def test_compact_issue_only_project_preserves_scope_in_the_hook_and_runner(self):
        path = ledger(self.project)
        subprocess.run([sys.executable, str(FRAMEWORK / "documents/scripts/issue_log.py"), "compact",
                        "--project", str(self.project)], cwd=self.project, check=True, capture_output=True)
        database = path.with_name("phase-gates.sqlite3")
        self.assertTrue(database.is_file())
        for work in ("stock", "old", "unregistered"):
            with self.subTest(work=work):
                decision = self.hook(f"作業 ID　{work}\n{NEXT}　{NONE}")
                code, text, _ = self.invoke(finished(), work=work)
                if work == "stock":
                    self.assertEqual(decision.get("decision"), "block")
                    self.assertNotEqual(code, 0)
                    for output in (decision["reason"], text):
                        self.assertIn("Q-072", output)
                        self.assertIn("受注仕様書", output)
                        self.assertNotIn("Q-073", output)
                else:
                    self.assertEqual(decision, {})
                    self.assertEqual(code, 0, text)
        database.write_bytes(b"unreadable shared database")
        self.assertEqual(self.hook(f"作業 ID　stock\n{NEXT}　{NONE}").get("decision"), "block")
        code, text, _ = self.invoke(finished(), work="stock")
        self.assertNotEqual(code, 0)
        self.assertIn("台帳", text)

    def test_cli_keeps_concrete_questions_advice_holds_and_failures(self):
        for status, action in [("確認待ち", "発注者が対象の倉庫名を回答する。"),
                               ("相談", "担当者が比較表で年間費用の上限を決める。"),
                               ("保留", "運用担当が対象のバックアップを用意する。"),
                               ("失敗", "開発側が失敗した在庫CSVの入力行を確認する。")]:
            with self.subTest(status=status):
                code, text, calls = self.invoke(finished(status=status, result="依頼の状況を回答した。", next_action=action))
                self.assertTrue(text.rstrip().endswith(action), text)
                self.assertEqual(len(calls), 1)
                self.assertEqual(code == 0, status != "失敗")

    def test_passing_one_gate_does_not_complete_the_registered_scope(self):
        ledger(self.project)
        path = self.project / ".compass/records/phase-gates.sqlite3"
        with contextlib.closing(sqlite3.connect(path)) as db:
            db.execute("CREATE TABLE phase_gates (work_id TEXT, phase TEXT, value TEXT)")
            for work, phase, scope in [("old", "detailed-design", ["detailed-design", "implementation"]),
                                       ("done", "requirements-definition", ["requirements-definition"])]:
                db.execute("INSERT INTO phase_gates VALUES(?,?,?)", (work, phase, json.dumps({
                    "scope": scope, "status": "通過", "mode": "production", "targets": [], "inputs": {}})))
            db.commit()
        code, text, calls = self.invoke(finished(), work="old")
        self.assertNotEqual(code, 0)
        self.assertIn("実装", text.split(NEXT)[-1])
        self.assertEqual(len(calls), 1)
        self.assertEqual(self.hook(f"作業 ID　old\n{NEXT}　{NONE}").get("decision"), "block")
        unrelated = finished(status="進行中", next_action="経理担当が伝票の清書を行う。")
        code, text, _ = self.invoke(unrelated, work="old")
        self.assertNotEqual(code, 0)
        self.assertIn("実装", text.split(NEXT)[-1])
        code, text, _ = self.invoke(finished(), work="done")
        self.assertEqual(code, 0, text)
        self.assertTrue(text.rstrip().endswith(NONE))
        self.assertNotIn("decision", self.hook(f"独立した質問の回答は2件だよ。\n{NEXT}　{NONE}"))

    def test_cli_uses_explicit_cross_work_link_and_detects_changed_gate_evidence(self):
        ledger(self.project)
        path = self.project / ".compass/records/phase-gates.sqlite3"
        proof = self.project / "design.md"
        proof.write_bytes(b"After")
        with contextlib.closing(sqlite3.connect(path)) as db:
            db.execute("CREATE TABLE phase_gates (work_id TEXT, phase TEXT, value TEXT)")
            base = {"mode": "production", "targets": [], "inputs": {}, "scope": ["detailed-design"], "status": "通過"}
            for key, extra in (("linked", {"linked_issues": ["Q-072"]}),
                               ("stale", {"documents": {"design.md": hashlib.sha256(b"Before").hexdigest()}})):
                db.execute("INSERT INTO phase_gates VALUES (?,?,?)",
                           (key, "detailed-design", json.dumps({**base, **extra})))
            db.commit()
        code, text, _ = self.invoke(finished(), work="linked")
        self.assertNotEqual(code, 0)
        self.assertIn("Q-072 の決定を受注仕様書に反映", text.split(NEXT)[-1])
        code, text, _ = self.invoke(finished(), work="stale")
        self.assertNotEqual(code, 0)
        self.assertIn("詳細設計", text.split(NEXT)[-1])
        self.assertIn("保留", text.split(NEXT)[-1])

    def test_cli_supplies_the_authoritative_scope_to_the_model(self):
        ledger(self.project)
        _, _, calls = self.invoke(finished(), work="stock")
        prompt = calls[0][1]
        self.assertIn("Q-072", prompt)
        self.assertIn("受注仕様書", prompt)
        self.assertNotIn("Q-073", prompt)
        _, _, calls = self.invoke(finished(), work="unrelated")
        self.assertIn("未完了課題 0 件", calls[0][1])

    def test_naming_one_foreign_issue_does_not_import_sibling_issues_or_gates(self):
        path = ledger(self.project)
        path.write_text(path.read_text(encoding="utf-8").replace("Q-074 | old", "Q-074 | stock"), encoding="utf-8")
        with contextlib.closing(sqlite3.connect(path.parent / "phase-gates.sqlite3")) as db:
            db.execute("CREATE TABLE phase_gates (work_id TEXT, phase TEXT, value TEXT)")
            base = {"mode": "production", "targets": [], "inputs": {}, "scope": ["implementation"]}
            for work, status in [("done", "通過"), ("stock", "作業中")]:
                db.execute("INSERT INTO phase_gates VALUES(?,?,?)", (work, "implementation", json.dumps({**base, "status": status})))
            db.commit()
        scope = "作業 ID　done。参照する課題は Q-074。"
        self.assertNotIn("decision", self.hook(f"{scope}\n{NEXT}　{NONE}"))
        self.assertNotIn("decision", self.hook(f"Q-074 の状況を確認したよ。\n{NEXT}　{NONE}"))
        code, text, _ = self.invoke(finished(), work="done", prompt=scope)
        self.assertEqual(code, 0, text)
        for who in (self.hook(f"作業 ID　done。Q-073 を確認。\n{NEXT}　{NONE}").get("reason", ""),
                    self.invoke(finished(), work="done", prompt="Q-073 を確認")[1]):
            self.assertIn("Q-073", who)
            self.assertNotIn("Q-072", who)

    def test_deferred_reply_uses_its_recorded_followup_instead_of_asking_again(self):
        path = ledger(self.project)
        plan = "物流担当が集荷実績を集計する"
        path.write_text(f"""## 課題一覧

| 課題 ID | 作業 ID | 状態 | 確認事項 | 判断区分 | 決定責任者 | 回答・決定日 | 回答・決定内容 | 次の確認・対応予定（補足） |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| Q-085 | order | 確認待ち | 締切時刻 | 顧客判断 | 受注責任者 | 2026-11-22 | 判断保留（実績資料を待つ） | {plan} |
""", encoding="utf-8")
        old = "受注責任者が Q-085 の締切時刻を選択する。"
        correction = self.hook(f"作業 ID　order\n{NEXT}　{old}")
        self.assertEqual(correction.get("decision"), "block")
        self.assertIn(plan, correction["reason"])
        code, text, _ = self.invoke(finished(), work="order")
        self.assertNotEqual(code, 0)
        self.assertIn(plan, text.split(NEXT)[-1])
        self.assertNotIn("決定を回答", text.split(NEXT)[-1])
        valid = f"Q-085 の次の操作として{plan}。"
        self.assertNotIn("decision", self.hook(f"作業 ID　order\n{NEXT}　{valid}"))

    def test_complete_status_requires_exact_no_further_action(self):
        action = "経理担当が関係のない台帳の棚卸を始める。"
        code, text, _ = self.invoke(finished(next_action=action))
        self.assertNotEqual(code, 0)
        self.assertNotIn(action, text)
        for status in ("回答", "相談"):
            code, text, _ = self.invoke(finished(status=status, next_action="発注者が予算表の上限額を選択する。"))
            self.assertEqual(code, 0, text)

    def test_closed_issue_with_changed_versioned_evidence_needs_development_check_without_a_gate(self):
        path = ledger(self.project)
        proof = self.project / "orders.md"
        proof.write_text("# 受注仕様書\n\n発送日は翌営業日。\n", encoding="utf-8")
        saved_version = json.dumps({"orders.md": hashlib.sha256(proof.read_bytes()).hexdigest()})
        path.write_text(f"""## 課題一覧

| 課題 ID | 作業 ID | 状態 | 判断区分 | 確認事項 | 回答・決定内容 | 反映先 | 確認版 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| Q-090 | order | 完了 | 顧客判断 | 発送日 | 発送日は翌営業日 | orders.md#受注仕様書 | {saved_version} |
| Q-091 | legacy | 完了 | 開発判断 | 受付時刻 | 9時 | 集計表 | |
""", encoding="utf-8")
        self.assertEqual(self.invoke(finished(), work="order")[0], 0)
        proof.write_bytes(b"changed")
        code, text, _ = self.invoke(finished(), work="order")
        self.assertNotEqual(code, 0)
        action = text.split(NEXT)[-1]
        for item in ("開発", "Q-090", "受注仕様書", "確認"):
            self.assertIn(item, action)
        self.assertEqual(self.hook(f"作業 ID　order\n{NEXT}　{NONE}").get("decision"), "block")
        self.assertEqual(self.invoke(finished(), work="legacy")[0], 0)
        self.assertFalse((path.parent / "phase-gates.sqlite3").exists())

    def test_waiting_customer_gets_their_decision_and_deadline(self):
        path = ledger(self.project)
        path.write_text("""## 課題一覧

| 課題 ID | 作業 ID | 状態 | 確認事項 | 判断区分 | 決定責任者 | 共有範囲 | 顧客向け確認事項 | 顧客向け回答期限 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| Q-081 | order | 確認待ち | 内部の受注閾値の仕様 | 顧客判断 | 受注責任者 | 顧客共有 | 発送日の選択 | 受注レビュー |
""", encoding="utf-8")
        code, text, _ = self.invoke(finished(), work="order")
        self.assertNotEqual(code, 0)
        action = text.split(NEXT)[-1]
        for value in ("受注責任者", "受注レビュー", "発送日の選択", "Q-081"):
            self.assertIn(value, action)
        self.assertNotIn("内部の", action)
        self.assertNotIn("受領", action)
        valid = f"作業 ID　order\n{NEXT}　受注責任者が受注レビューまでに Q-081 の発送日を選択する。"
        self.assertNotIn("decision", self.hook(valid))
        source = path.read_text(encoding="utf-8")
        for deadline, expected in (("2026-12-31T15:01:59.876543Z", "2027/01/01 00:01"),
                                   ("2026-11-22T16:02:30Zまでに", "2026/11/23 01:02"),
                                   ("2026-12-31", "2026/12/31")):
            with self.subTest(deadline=deadline):
                path.write_text(source.replace("受注レビュー", deadline), encoding="utf-8")
                code, text, _ = self.invoke(finished(), work="order")
                self.assertNotEqual(code, 0)
                action = text.split(NEXT)[-1]
                self.assertIn(expected + "までに", action)
                self.assertNotIn(deadline, action)
                self.assertNotIn("decision", self.hook(f"作業 ID　order\n{NEXT}　{action.strip()}"))

    def test_native_recommendation_assigns_the_actual_holder_and_keeps_the_deadline(self):
        path = ledger(self.project)
        for action in ("顧客が Q-072 の決定を受注仕様書に反映する。", "物流責任者が Q-072 の決定を受注仕様書に記載する。"):
            self.assertEqual(self.hook(f"作業 ID　stock\n{NEXT}　{action}").get("decision"), "block")
        valid = "設計担当者が Q-072 の決定に合わせて受注仕様書を改訂する。"
        self.assertNotIn("decision", self.hook(f"作業 ID　stock\n{NEXT}　{valid}"))
        path.write_text("""## 課題一覧

| 課題 ID | 作業 ID | 状態 | 判断区分 | 決定責任者 | 共有範囲 | 顧客向け確認事項 | 顧客向け回答期限 |
| --- | --- | --- | --- | --- | --- | --- | --- |
| Q-081 | order | 確認待ち | 顧客判断 | 受注責任者 | 顧客共有 | 発送日の選択 | 受注レビュー |
""", encoding="utf-8")
        for action in ("開発側が Q-081 の受注責任者からの回答を待つ。", "受注責任者が Q-081 の発送日を選ぶ。"):
            self.assertEqual(self.hook(f"作業 ID　order\n{NEXT}　{action}").get("decision"), "block")
        valid = "受注責任者は受注レビューまでに Q-081 の発送日を確定する。"
        self.assertNotIn("decision", self.hook(f"作業 ID　order\n{NEXT}　{valid}"))


if __name__ == "__main__":
    unittest.main()
