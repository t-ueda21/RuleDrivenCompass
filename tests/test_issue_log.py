"""Exercise the installed issue ledger format, decisions and evidence through its CLI."""

import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from textwrap import dedent


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "plugins/compass/skills/compass-setup/assets/compass/documents/scripts/issue_log.py"
BASE = {
    "作業 ID": "booking", "発生フェーズ": "要件定義", "確認事項": "同時予約の採用順",
    "判断区分": "顧客判断", "決定責任者": "業務責任者", "判定工程": "requirements-definition",
    "判定時点": "完了前", "共有範囲": "顧客共有", "顧客向け確認事項": "同時予約は先着順ですか？",
    "顧客向け回答期限": "2026-11-27",
}
ANSWER = {"回答・決定内容": "受付順。議事録の社内注記あり", "判断根拠・参照先": "11/22 議事録 #4",
          "顧客向け決定内容": "同時予約は受付順で確定します。"}
PROOF = {"反映先": "要件 B-1", "反映確認・証跡": "B-1 と確認試験の一致を確認",
         "顧客向け反映先": "予約仕様 B-1"}


def table(columns, rows):
    lines = [columns, ["---"] * len(columns), *rows]
    return "\n".join("| " + " | ".join(row) + " |" for row in lines) + "\n"


class IssueLogTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.project = Path(tmp.name)
        self.path = self.project / ".compass/records/issue-log.md"
        self.path.parent.mkdir(parents=True)
        self.env = {**os.environ, "PYTHONUTF8": "1", "PYTHONDONTWRITEBYTECODE": "1"}

    def command(self, operation, *, qid="Q-001", fields=None, actor="記録担当", extra=(), ok=True):
        args = [sys.executable, "-B", str(SCRIPT), operation, "--project", str(self.project)]
        if operation != "show":
            args += ["--actor", actor, "--date", "2026-11-22"]
        if qid:
            args += ["--id", qid]
        if fields is not None:
            with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=self.project,
                                             suffix=".json", delete=False) as fp:
                json.dump(fields, fp, ensure_ascii=False)
            args += ["--fields", fp.name]
        result = subprocess.run([*args, *extra], capture_output=True, env=self.env,
                                encoding="utf-8", timeout=30)
        if ok:
            self.assertEqual(result.returncode, 0, result.stderr)
        else:
            self.assertNotEqual(result.returncode, 0)
        return result

    def read(self):
        # Exercise the exact gate/export API independently of the interactive show command.
        code = ("from pathlib import Path\nimport json,sys\nfrom issue_log import read_ledger\n"
                "print(json.dumps(read_ledger(Path(sys.argv[1]))))")
        result = subprocess.run([sys.executable, "-B", "-c", code, str(self.path)],
                                env={**self.env, "PYTHONPATH": str(SCRIPT.parent)},
                                capture_output=True, encoding="utf-8", timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def register(self, **changes):
        return self.command("register", fields={**BASE, **changes})

    def decide(self):
        self.command("ask", fields={"確認先": "業務責任者"})
        self.command("decide", fields=ANSWER)

    def test_missing_ledger_is_empty_and_read_only(self):
        self.assertEqual(self.read(), [[], []])
        self.assertFalse(self.path.exists())

    def test_customer_lifecycle_and_immutable_snapshots(self):
        self.register()
        self.assertEqual(self.read()[0][0]["状態"], "未照会")
        self.assertEqual(self.read()[0][0]["確認日"], "")
        self.command("ask", fields={"確認先": "業務責任者"})
        self.command("decide", fields=ANSWER)
        current, history = self.read()
        self.assertEqual([r["状態"] for r in history], ["未照会", "確認待ち", "対応待ち"])
        self.assertEqual(history[1]["顧客向け決定内容"], "")
        self.assertEqual(current[0]["確認版"], "")
        (self.project / "spec.md").write_bytes(b"B-1 first")
        (self.project / "test.txt").write_bytes(b"B-1 passed")
        self.command("reflect", fields=PROOF, extra=["--evidence", "spec.md", "--evidence", "test.txt"])
        current, history = self.read()
        self.assertEqual([r["操作"] for r in history], ["登録", "照会", "決定", "反映"])
        self.assertEqual(current[0]["状態"], "完了")
        self.assertEqual(history[-1]["顧客向け反映先"], "予約仕様 B-1")
        self.assertEqual(json.loads(current[0]["確認版"]),
                         {"spec.md": hashlib.sha256(b"B-1 first").hexdigest(),
                          "test.txt": hashlib.sha256(b"B-1 passed").hexdigest()})
        shown = json.loads(self.command("show").stdout)
        dates = {"2026-11-22": "2026/11/22", "2026-11-27": "2026/11/27"}
        expected = [[{key: dates.get(value, value) for key, value in row.items()} for row in rows]
                    for rows in (current, history)]
        self.assertEqual([shown["current"], shown["history"]], expected)

    def test_date_only_cli_and_markdown_fields_do_not_invent_a_time(self):
        registered = json.loads(self.register().stdout)
        asked = json.loads(self.command("ask", fields={"確認先": "業務責任者"}).stdout)
        decided = json.loads(self.command("decide", fields=ANSWER, extra=["--date", "2026-11-23"]).stdout)
        shown = json.loads(self.command("show").stdout)
        markdown = re.sub(r"<!--.*?-->", "", self.path.read_text(encoding="utf-8"))
        for name, actual, expected in (
            ("登録後の回答期限", registered["顧客向け回答期限"], "2026/11/27"),
            ("照会後の確認日", asked["確認日"], "2026/11/22"),
            ("決定後の回答日", decided["回答・決定日"], "2026/11/23"),
            ("履歴の記録日", [event["記録日"] for event in shown["history"]],
             ["2026/11/22", "2026/11/22", "2026/11/23"]),
        ):
            with self.subTest(name=name):
                self.assertEqual(actual, expected)
        for expected in ("2026/11/22", "2026/11/23", "2026/11/27"):
            with self.subTest(markdown=expected):
                self.assertIn(f"| {expected} |", markdown)
        self.assertNotIn("00:00", markdown)

    def test_timestamp_deadline_rolls_over_in_japan_and_retains_its_exact_source(self):
        exact = "2026-11-27T15:05:59.123456Z"
        fields = {**BASE, "顧客向け回答期限": exact}
        options = ["--operation-id", "registration"]
        registered = json.loads(self.command("register", fields=fields, extra=options).stdout)
        before = self.path.read_bytes()
        self.command("register", fields=fields, extra=options)
        self.command("register", fields={**fields, "顧客向け回答期限": exact.replace("59.", "57.")},
                     extra=options, ok=False)
        self.assertEqual(self.path.read_bytes(), before)
        prose = "要件定義レビューまで（資料の日付は 2026-11-28）"
        result = self.command("update", fields={"顧客向け回答期限": prose}, extra=["--reason", "日程の変更"])
        current, history = self.read()
        self.assertEqual(history[0]["顧客向け回答期限"], exact)
        self.assertEqual(current[0]["顧客向け回答期限"], prose)
        prose_display = "要件定義レビューまで（資料の日付は 2026/11/28）"
        self.assertEqual(json.loads(result.stdout)["顧客向け回答期限"], prose_display)
        shown = json.loads(self.command("show").stdout)
        markdown = re.sub(r"<!--.*?-->", "", self.path.read_text(encoding="utf-8"))
        for text in (registered["顧客向け回答期限"], shown["history"][0]["顧客向け回答期限"]):
            with self.subTest(display=text):
                self.assertEqual(text, "2026/11/28 00:05")
        self.assertIn("| 2026/11/28 00:05 |", markdown)
        self.assertNotIn(exact, markdown)
        self.assertIn(prose_display, markdown)

    def test_deadline_dates_within_prose_keep_urls_and_round_trip_exact_time(self):
        source = "2026-11-22T16:02:30Zまでに回答。次回は2026-12-01（資料 https://example.jp/2026-11-22）。"
        expected = "2026/11/23 01:02までに回答。次回は2026/12/01（資料 https://example.jp/2026-11-22）。"
        fields = {**BASE, "顧客向け回答期限": source}
        options = ["--operation-id", "deadline"]
        creation = self.command("register", fields=fields, extra=options)
        self.command("ask", fields={"確認先": "担当者"})
        before = self.path.read_bytes()
        self.command("register", fields=fields, extra=[*options, "--date", "2026/11/22"])
        self.command("register", fields={**fields, "顧客向け回答期限": source.replace(":30Z", ":31Z")},
                     extra=options, ok=False)
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(self.read()[0][0]["顧客向け回答期限"], source)
        shown = json.loads(self.command("show").stdout)
        self.assertEqual(json.loads(creation.stdout)["顧客向け回答期限"], expected)
        self.assertEqual([event["顧客向け回答期限"] for event in shown["history"]], [expected, expected])
        markdown = self.path.read_text(encoding="utf-8")
        self.assertIn(f"| {expected} |", re.sub(r"<!--.*?-->", "", markdown))
        for hidden in re.findall(r"<!--(.*?)-->", markdown):
            self.assertNotIn("回答", hidden)
            self.assertNotIn("https", hidden)

    def test_legacy_iso_hash_revision_and_history_survive_slash_date_replay(self):
        template = SCRIPT.parents[2] / "workflow/issue-tracking/references/template.md"
        headings = [line.strip("| ").split(" | ") for line in template.read_text(encoding="utf-8").splitlines()
                    if line.startswith("| 課題 ID |")]
        current = dict.fromkeys(headings[0], "") | BASE | {"課題 ID": "Q-001", "状態": "未照会"}
        payload = ["register", "記録担当", "2026-11-22", "", BASE, []]
        signature = hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
        event = dict.fromkeys(headings[1], "") | current | {
            "操作": "登録", "記録日": "2026-11-22", "記録者": "記録担当", "操作 ID": "old-key", "入力SHA-256": signature,
        }
        legacy = ("## 課題一覧\n\n" + table(headings[0], [[current[col] for col in headings[0]]])
                  + "\n## 意思決定履歴\n\n" + table(headings[1], [[event[col] for col in headings[1]]]))
        self.path.write_bytes(legacy.encode())
        revision = hashlib.sha256(json.dumps([current, [event]], sort_keys=True, ensure_ascii=False).encode()).hexdigest()
        shown = json.loads(self.command("show").stdout)
        self.assertEqual(shown["revision"], revision)
        self.assertEqual(shown["history"][0]["入力SHA-256"], signature)
        self.command("register", fields={**BASE, "顧客向け回答期限": "2026/11/27"},
                     extra=["--operation-id", "old-key", "--date", "2026/11/22"])
        self.assertEqual(self.path.read_bytes(), legacy.encode())
        self.command("ask", fields={"確認先": "担当者"}, extra=["--if-revision", revision, "--date", "2026/11/23"])
        changed = self.path.read_bytes()
        self.assertIn(legacy.encode().splitlines(keepends=True)[-1], changed)
        for invalid in ("2026-11-22", "2026/02/29", "2026/11/24 00:00"):
            with self.subTest(invalid=invalid):
                self.command("update", fields={"顧客向け回答期限": "審査会まで"},
                             extra=["--reason", "日程の変更", "--date", invalid], ok=False)
                self.assertEqual(self.path.read_bytes(), changed)
        self.assertEqual([row["記録日"] for row in self.read()[1]], ["2026-11-22", "2026-11-23"])

    def test_legacy_timestamp_deadline_retains_its_original_cell_when_history_gains_columns(self):
        deadline = "2026-11-27T23:52:44-05:00"
        fields = {**BASE, "顧客向け回答期限": deadline}
        current = {"課題 ID": "Q-001", "状態": "未照会", **fields}
        event = {"記録日": "2026-11-22", "操作": "登録", "記録者": "記録担当", **current}
        legacy = ("## 課題一覧\n\n" + table(list(current), [list(current.values())])
                  + "\n## 意思決定履歴\n\n" + table(list(event), [list(event.values())]))
        self.path.write_bytes(legacy.encode())
        self.command("register", fields=fields, extra=["--date", "2026/11/22"])
        self.assertEqual(self.path.read_bytes(), legacy.encode())
        self.command("update", fields={"次の確認・対応予定（補足）": "店舗で確認"}, extra=["--reason", "確認先を追記"])
        current_rows, history = self.read()
        self.assertEqual([row["顧客向け回答期限"] for row in [*current_rows, *history]], [deadline] * 3)
        shown = json.loads(self.command("show").stdout)
        self.assertEqual([row["顧客向け回答期限"] for row in shown["history"]], ["2026/11/28 13:52"] * 2)
        lines = self.path.read_text(encoding="utf-8").splitlines()
        self.assertIn(f"| {deadline} |", next(line for line in lines if " | 登録 | " in line))
        new_snapshot = next(line for line in lines if " | 更新 | " in line)
        self.assertIn("| 2026/11/28 13:52 |", re.sub(r"<!--.*?-->", "", new_snapshot))

    def test_edited_timestamp_or_arbitrary_hidden_deadline_fails_before_output(self):
        source = "2026-11-27T15:05:59.123456Z"
        self.register(顧客向け回答期限=source)
        original = self.path.read_text(encoding="utf-8")
        self.assertIn("2026/11/28 00:05", original)
        for label, tampered in (("表示時刻", original.replace("2026/11/28 00:05", "2026/11/28 00:06")),
                                ("元の日時", original.replace(source, "非公開の検討理由"))):
            with self.subTest(label=label):
                self.path.write_text(tampered, encoding="utf-8")
                result = self.command("show", ok=False)
                self.assertEqual(result.stdout, "")
                self.assertNotIn("非公開の検討理由", result.stderr)

    def test_omitted_date_uses_japan_when_the_utc_host_is_still_on_the_previous_day(self):
        clock_test = dedent("""\
            import datetime
            import sys
            from unittest.mock import patch

            class Clock(datetime.datetime):
                @classmethod
                def now(cls, tz=None):
                    instant = cls(2026, 11, 22, 15, 1, tzinfo=datetime.timezone.utc)
                    return instant.astimezone(tz) if tz else instant.replace(tzinfo=None)

            class HostDay(datetime.date):
                @classmethod
                def today(cls):
                    return cls(2026, 11, 22)

            with patch.object(datetime, "datetime", Clock), patch.object(datetime, "date", HostDay):
                from issue_log import main
                sys.exit(main(sys.argv[1:]))
            """)
        fields = self.project / "register.json"
        fields.write_text(json.dumps(BASE), encoding="utf-8")
        result = subprocess.run([sys.executable, "-B", "-c", clock_test, "register", "--project", str(self.project),
                                 "--actor", "記録担当", "--fields", str(fields)],
                                env={**self.env, "PYTHONPATH": str(SCRIPT.parent)}, capture_output=True,
                                encoding="utf-8", timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(self.command("show").stdout)["history"][0]["記録日"], "2026/11/23")

    def test_internal_decision_reopens_without_claiming_customer_contact(self):
        fields = {**BASE, "判断区分": "開発判断", "決定責任者": "開発担当", "共有範囲": "内部限定"}
        self.command("discover", fields=fields)
        self.command("decide", actor="開発担当", fields={"回答・決定内容": "排他制御", "判断根拠・参照先": "同時実行試験"})
        self.command("reopen", extra=["--reason", "障害時に再検討"])
        current, history = self.read()
        self.assertEqual([r["状態"] for r in history], ["未照会", "対応待ち", "未照会"])
        self.assertEqual(history[1]["回答・決定内容"], "排他制御")
        self.assertEqual(history[1]["記録者"], "開発担当")
        self.assertEqual(history[1]["記録日"], "2026-11-22")
        self.assertEqual(history[2]["操作理由"], "障害時に再検討")
        for field in ("回答・決定内容", "確認先", "確認日", "回答・決定日", "顧客向け決定内容", "確認版"):
            self.assertEqual(current[0][field], "")
        self.command("decide", actor="開発担当", fields={"回答・決定内容": "一意制約", "判断根拠・参照先": "設計更新"})
        current, history = self.read()
        self.assertEqual(current[0]["回答・決定内容"], "一意制約")
        self.assertEqual([h["回答・決定内容"] for h in history if h["操作"] == "決定"], ["排他制御", "一意制約"])

    def test_retries_and_conflicts_do_not_overwrite_decisions_or_append_events(self):
        self.command("discover", qid="", fields=BASE)
        self.command("register", qid="", fields=BASE)
        self.command("register", fields=BASE)
        self.decide()
        before = self.path.read_bytes()
        self.command("decide", fields=ANSWER)
        self.assertEqual(self.path.read_bytes(), before)
        self.command("register", fields={**BASE, "確認事項": "別の事項"}, ok=False)
        self.command("decide", fields={**ANSWER, "回答・決定内容": "逆順"}, ok=False)
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(len(self.read()[0]), 1)

    def test_incomplete_forged_or_external_evidence_cannot_complete(self):
        self.register()
        self.command("ask", fields={"確認先": "業務責任者"})
        self.command("decide", fields={"回答・決定内容": "受付順", "判断根拠・参照先": "未確認（回答待ち）"}, ok=False)
        self.command("decide", fields=ANSWER)
        original = self.path.read_bytes()
        for opts in ([], ["--evidence", "no-file"], ["--evidence", str(SCRIPT)],
                     ["--evidence", ".compass/records/issue-log.md"]):
            with self.subTest(opts=opts):
                self.command("reflect", fields=PROOF, extra=opts, ok=False)
        self.command("update", fields={"状態": "完了", "確認版": "{}"}, extra=["--reason", "直接入力"], ok=False)
        self.assertEqual(self.path.read_bytes(), original)

    def test_six_column_migration_keeps_previous_outcome_without_inventing_an_answer(self):
        cols = ["課題 ID", "発生フェーズ", "確認事項", "回答・決定内容", "反映先", "状態"]
        header = "# 課題管理表\n\n## 文書管理\n\n原本そのまま\n\n## 変更履歴\n\n初版を承認\n\n## 課題一覧\n\n"
        tail = "\n補足の説明はここに残す。\n\n## 承認メモ\n\n後続文書。\n"
        self.path.write_text(header + table(cols, [["Q-009", "設計", "旧論点", "旧回答", "[旧](doc)", "完了"]])
                             + tail, encoding="utf-8")
        current, history = self.read()
        self.assertEqual(history, [])
        self.assertEqual(current[0]["共有範囲"], "内部限定")
        self.assertEqual(current[0]["確認日"], "")
        self.command("reopen", qid="Q-009", extra=["--reason", "要件の変更"])
        self.command("register", qid="", fields=BASE)
        current, history = self.read()
        self.assertEqual([row["課題 ID"] for row in current], ["Q-009", "Q-010"])
        self.assertEqual([(h["操作"], h["回答・決定内容"]) for h in history[:2]],
                         [("引継ぎ", "旧回答"), ("再検討", "")])
        updated = self.path.read_text(encoding="utf-8")
        self.assertTrue(updated.startswith(header))
        self.assertIn(tail, updated)

    def test_thirteen_column_and_custom_fields_preserve_escaped_text_and_metadata(self):
        cols = ["課題 ID", "発生フェーズ", "状態", "確認事項", "確認先", "確認日", "回答・決定日",
                "回答・決定内容", "判断根拠・参照先", "反映先", "反映確認・証跡", "影響する項目・範囲（補足）",
                "次の確認・対応予定（補足）", "旧版独自欄"]
        row = ["Q-007", "設計", "確認待ち", r"A\|B", "設計者", "", "", "", "", "", "", "", "", r"C:\資料"]
        self.path.write_text("# 旧台帳\n## 課題一覧\n\n" + table(cols, [row]), encoding="utf-8-sig")
        self.register()
        current, history = self.read()
        self.assertEqual((current[0]["確認事項"], current[0]["旧版独自欄"]), ("A|B", r"C:\資料"))
        self.assertEqual([h["課題 ID"] for h in history], ["Q-001"])
        self.assertTrue(self.path.read_bytes().startswith(b"\xef\xbb\xbf"))

    def test_duplicate_ids_broken_rows_and_snapshot_drift_are_rejected(self):
        cols = ["課題 ID", "発生フェーズ", "確認事項", "回答・決定内容", "反映先", "状態"]
        row = ["Q-009", "設計", "旧論点", "旧回答", "doc", "完了"]
        for rows in ([row, row], [row[:-1]], [["", *row[1:]]]):
            with self.subTest(rows=rows):
                original = "# 課題管理表\n## 課題一覧\n\n" + table(cols, rows)
                self.path.write_text(original, encoding="utf-8")
                self.command("register", fields=BASE, ok=False)
                self.assertEqual(self.path.read_text(encoding="utf-8"), original)
        self.path.unlink()
        self.register()
        self.path.write_text(self.path.read_text(encoding="utf-8").replace("同時予約の採用順", "外部編集", 1),
                             encoding="utf-8")
        self.command("show", ok=False)

    def test_different_processes_allocate_distinct_ids_under_contention(self):
        def create(index):
            self.command("register", qid="", fields={**BASE, "確認事項": f"論点 {index}"})

        with ThreadPoolExecutor(max_workers=6) as pool:
            list(pool.map(create, range(10)))
        current, history = self.read()
        self.assertEqual({h["課題 ID"] for h in current}, {f"Q-{n:03}" for n in range(1, 11)})
        self.assertEqual(len(history), 10)

    def test_evidence_problems_report_changed_missing_and_unsafe_paths(self):
        self.register()
        self.decide()
        (self.project / "spec.md").write_bytes(b"witness")
        self.command("reflect", fields=PROOF, extra=["--evidence", "spec.md"])
        code = ("from pathlib import Path\nimport json,sys\nfrom issue_log import reflection_problems\n"
                "root=Path(sys.argv[1]); row=json.load(sys.stdin)\n"
                "print(json.dumps(reflection_problems(root, row)))")

        def problems(row):
            r = subprocess.run([sys.executable, "-B", "-c", code, str(self.project)], input=json.dumps(row),
                               env={**self.env, "PYTHONPATH": str(SCRIPT.parent)}, capture_output=True,
                               encoding="utf-8", check=True, timeout=30)
            return json.loads(r.stdout)

        row = self.read()[0][0]
        self.assertEqual(problems(row), [])
        (self.project / "spec.md").write_bytes(b"changed")
        self.assertIn("spec.md", " ".join(problems(row)))
        (self.project / "spec.md").unlink()
        self.assertIn("spec.md", " ".join(problems(row)))
        for raw in ("bogus", "{}", '{"../outside":"x"}', json.dumps({str(SCRIPT): "a" * 64})):
            self.assertTrue(problems({**row, "確認版": raw}))

    def test_resharing_after_revocation_requires_new_public_text(self):
        self.register()
        self.decide()
        (self.project / "spec.md").write_bytes(b"B-1")
        self.command("reflect", fields=PROOF, extra=["--evidence", "spec.md"])
        self.command("update", fields={"共有範囲": "内部限定"}, extra=["--reason", "共有の取消"])
        public = ("顧客向け確認事項", "顧客向け決定内容", "顧客向け回答期限", "顧客向け反映先")
        current, history = self.read()
        self.assertEqual([current[0][k] for k in public], [""] * 4)
        self.assertEqual(history[-2]["顧客向け反映先"], "予約仕様 B-1")
        self.command("update", fields={"顧客向け決定内容": "内部の下書き"}, extra=["--reason", "下書き"])
        self.command("update", fields={"共有範囲": "顧客共有", "顧客向け決定内容": "今回の案内"},
                     extra=["--reason", "今回の文面だけを再共有"])
        current, _ = self.read()
        self.assertEqual([current[0][k] for k in public], ["", "今回の案内", "", ""])

    def test_escaped_delimiters_trailing_backslashes_and_multiline_answers(self):
        cols = ["課題 ID", "状態", "確認事項", "反映先"]
        compact = "|Q-009|完了|選択 A\\|B|C:\\資料\\\\|\n"
        self.path.write_text("## 課題一覧\n\n" + table(cols, []) + compact, encoding="utf-8")
        current, _ = self.read()
        self.assertEqual(current[0]["反映先"], "C:\\資料\\")
        self.assertEqual(current[0]["確認事項"], "選択 A|B")
        text = "記号 \\| と \\\\|、UNC \\\\server\\資料\\\n2行目の末尾\\"
        self.register(確認事項=text)
        current, history = self.read()
        self.assertEqual(current[-1]["確認事項"], text)
        self.assertEqual(history[-1]["確認事項"], text)

    def test_crashed_writer_releases_lock_and_preserves_existing_ledger(self):
        self.register()
        before = self.path.read_bytes()
        code = ("import issue_log,os,sys\nfrom pathlib import Path\n"
                "issue_log.replace_document=lambda *args: os._exit(61)\n"
                "issue_log.main(['ask','--project',sys.argv[1],'--id','Q-001','--actor','記録担当',"
                "'--fields',sys.argv[2]])")
        data = self.project / "ask.json"
        data.write_text(json.dumps({"確認先": "店舗責任者"}), encoding="utf-8")
        result = subprocess.run([sys.executable, "-B", "-c", code, str(self.project), str(data)],
                                env={**self.env, "PYTHONPATH": str(SCRIPT.parent)},
                                capture_output=True, encoding="utf-8", timeout=30)
        self.assertEqual(result.returncode, 61, result.stderr)
        self.assertEqual(self.path.read_bytes(), before)
        self.command("ask", fields={"確認先": "店舗責任者"})
        self.assertEqual([e["操作"] for e in self.read()[1]], ["登録", "照会"])

    def test_past_conflicting_history_cannot_be_hidden_by_a_matching_last_snapshot(self):
        self.register()
        self.decide()
        (self.project / "spec.md").write_bytes(b"B-1")
        self.command("reflect", fields=PROOF, extra=["--evidence", "spec.md"])
        lines = self.path.read_text(encoding="utf-8").splitlines(keepends=True)
        ask = next(i for i, line in enumerate(lines) if " | 照会 | " in line)
        decide = next(i for i, line in enumerate(lines) if " | 決定 | " in line)
        lines[ask], lines[decide] = lines[decide], lines[ask]
        self.path.write_text("".join(lines), encoding="utf-8")
        self.command("show", ok=False)

    def test_metadata_update_cannot_erase_a_registered_deadline(self):
        self.register()
        before = self.path.read_bytes()
        self.command("update", fields={"判定工程": ""}, extra=["--reason", "失効"], ok=False)
        self.assertEqual(self.path.read_bytes(), before)

    def test_project_text_round_trips_on_a_japanese_windows_console(self):
        self.env["PYTHONIOENCODING"] = "cp932"
        self.env["PYTHONUTF8"] = "0"
        name = "確認📅"
        data = self.project / "register.json"
        data.write_text(json.dumps({**BASE, "確認事項": name}), encoding="utf-8")
        args = [sys.executable, "-B", str(SCRIPT), "register", "--project", str(self.project),
                "--actor", "記録担当", "--fields", str(data)]
        result = subprocess.run(args, capture_output=True, env=self.env, encoding="cp932", timeout=30)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["確認事項"], name)
        self.assertIn(name, self.path.read_text(encoding="utf-8"))

    def test_manual_save_during_a_cli_update_keeps_the_edit_and_reports_a_conflict(self):
        self.register()
        original = self.path.read_bytes()
        code = ("import issue_log,sys\nfrom pathlib import Path\n"
                "write=issue_log.replace_document\n"
                "def editor_saves(path,before,content):\n"
                "    path.write_bytes(before+b'\\nHuman revision.\\n')\n"
                "    write(path,before,content)\n"
                "issue_log.replace_document=editor_saves\n"
                "sys.exit(issue_log.main(['ask','--project',sys.argv[1],'--id','Q-001',"
                "'--actor','記録担当','--fields',sys.argv[2]]))")
        data = self.project / "ask.json"
        data.write_text(json.dumps({"確認先": "店舗責任者"}), encoding="utf-8")
        result = subprocess.run([sys.executable, "-B", "-c", code, str(self.project), str(data)],
                                env={**self.env, "PYTHONPATH": str(SCRIPT.parent)},
                                capture_output=True, encoding="utf-8", timeout=30)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("最新版", result.stderr)
        self.assertEqual(self.path.read_bytes(), original + b"\nHuman revision.\n")

    def test_literal_markup_and_unicode_line_separators_survive_markdown_storage(self):
        source = "HTML の <br /> は例示。\nURL の \\<br />、文中の\u2028折返し"
        self.register(確認事項=source)
        current, history = self.read()
        self.assertEqual(current[0]["確認事項"], source)
        self.assertEqual(history[0]["確認事項"], source)

    def test_replayed_old_reopen_and_decision_do_not_replace_the_new_decision(self):
        self.command("register", fields={**BASE, "判断区分": "開発判断"}, extra=["--date", "2026-11-19"])
        first = {"回答・決定内容": "DBで検査", "判断根拠・参照先": "会議A"}
        next_answer = {"回答・決定内容": "一意制約", "判断根拠・参照先": "会議B"}
        reopen = ["--date", "2026-11-21", "--reason", "競合条件を再確認"]
        self.command("decide", fields=first, extra=["--date", "2026-11-20"])
        self.command("reopen", extra=reopen)
        self.command("decide", fields=next_answer)
        before = self.path.read_bytes()
        self.command("reopen", extra=reopen)
        self.command("decide", fields=first, extra=["--date", "2026-11-20"])
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(self.read()[0][0]["回答・決定内容"], "一意制約")

    def test_same_day_new_ids_record_distinct_decisions_and_reused_keys_require_same_input(self):
        self.register(判断区分="開発判断")
        fields = {"回答・決定内容": "一意制約", "判断根拠・参照先": "負荷試験"}
        self.command("decide", fields=fields, extra=["--operation-id", "approval-1"])
        self.command("reopen", extra=["--reason", "条件を再評価", "--operation-id", "review-1"])
        # A delayed unkeyed copy of the first approval may not close the review.
        self.command("decide", fields=fields)
        self.assertEqual(self.read()[0][0]["状態"], "未照会")
        self.command("decide", fields=fields, extra=["--operation-id", "approval-2"])
        before = self.path.read_bytes()
        self.command("reopen", extra=["--reason", "条件を再評価", "--operation-id", "review-1"])
        self.command("decide", fields={**fields, "回答・決定内容": "別案"}, extra=["--operation-id", "approval-2"], ok=False)
        self.command("register", qid="Q-002", fields=BASE, extra=["--operation-id", "approval-2"], ok=False)
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual([e["操作 ID"] for e in self.read()[1] if e["操作"] == "決定"], ["approval-1", "approval-2"])

    def test_stale_question_sharing_and_reflection_cannot_roll_back_the_current_issue(self):
        self.register()
        first_ask = {"確認先": "業務責任者"}
        self.command("ask", fields=first_ask)
        self.command("ask", fields={"確認先": "代理責任者"})
        before = self.path.read_bytes()
        self.command("ask", fields=first_ask)
        self.assertEqual(self.path.read_bytes(), before)
        self.command("decide", fields=ANSWER)
        proof = self.project / "spec.md"
        proof.write_bytes(b"v1")
        self.command("reflect", fields=PROOF, extra=["--evidence", proof.name])
        original = self.read()[0][0]["確認版"]
        share = {"共有範囲": "顧客共有", "顧客向け決定内容": "旧公開文"}
        self.command("update", fields=share, extra=["--reason", "レビュー済み"])
        self.command("update", fields={"共有範囲": "内部限定"}, extra=["--reason", "公開解除"])
        proof.write_bytes(b"v2")
        before = self.path.read_bytes()
        self.command("update", fields=share, extra=["--reason", "レビュー済み"])
        self.command("reflect", fields=PROOF, extra=["--evidence", proof.name])
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(self.read()[0][0]["確認版"], original)
        self.command("reflect", fields={"反映確認・証跡": "v2確認"}, extra=["--evidence", proof.name, "--operation-id", "new-proof"])
        self.assertNotEqual(self.read()[0][0]["確認版"], original)

    def test_deferred_response_records_source_day_and_reason_without_another_question(self):
        self.command("register", fields=BASE, extra=["--date", "2026-11-19"])
        self.command("ask", fields={"確認先": "店舗責任者"}, extra=["--date", "2026-11-20"])
        fields = {"確認先": "店舗責任者", "判断根拠・参照先": "11月21日のメール 第2項",
                  "次の確認・対応予定（補足）": "店長会議の回答を待つ"}
        options = ["--date", "2026-11-21", "--reason", "店舗間の調整が必要"]
        self.command("defer", fields=fields, extra=options)
        self.command("defer", fields=fields, extra=options)
        current, history = self.read()
        self.assertEqual([e["操作"] for e in history], ["登録", "照会", "回答保留"])
        self.assertEqual(current[0]["状態"], "確認待ち")
        self.assertEqual(current[0]["確認日"], "2026-11-20")
        self.assertEqual(current[0]["回答・決定日"], "2026-11-21")
        self.assertEqual(current[0]["顧客向け決定内容"], "")
        self.assertEqual(history[-1]["操作理由"], "店舗間の調整が必要")
        self.assertEqual(history[-1]["判断根拠・参照先"], "11月21日のメール 第2項")
        self.command("decide", fields={"回答・決定内容": "取消は受付順"}, ok=False)
        self.command("decide", fields=ANSWER)
        self.assertEqual([r["状態"] for r in self.read()[1]][-2:], ["確認待ち", "対応待ち"])

    def test_publication_uses_the_same_cross_process_lock_as_writers(self):
        self.register()
        code = ("import issue_log, pathlib, sys, time\n"
                "path=pathlib.Path(sys.argv[1])\n"
                "with issue_log.ledger_lock(path):\n"
                "    print('locked', flush=True)\n"
                "    sys.stdin.readline()\n")
        with subprocess.Popen([sys.executable, "-B", "-c", code, str(self.path)],
                              env={**self.env, "PYTHONPATH": str(SCRIPT.parent)},
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              text=True, encoding="utf-8") as holder:
            try:
                self.assertEqual(holder.stdout.readline().strip(), "locked")
                with ThreadPoolExecutor(max_workers=1) as pool:
                    writer = pool.submit(self.command, "ask", fields={"確認先": "店舗責任者"})
                    try:
                        with self.assertRaises(TimeoutError):
                            writer.result(timeout=0.5)
                        self.assertEqual(self.read()[0][0]["状態"], "未照会")
                    finally:
                        holder.communicate("\n", timeout=5)
                    writer.result(timeout=5)
            finally:
                if holder.poll() is None:
                    holder.kill()
                    holder.communicate(timeout=5)
        self.assertEqual(self.read()[0][0]["状態"], "確認待ち")

    def test_same_day_first_delivery_can_require_the_reviewed_issue_revision(self):
        self.register(判断区分="開発判断")
        fields = {"回答・決定内容": "一意制約", "判断根拠・参照先": "設計の確認"}
        self.command("decide", fields=fields)
        shown = json.loads(self.command("show").stdout)
        self.assertIn("revision", shown)
        reviewed = shown["revision"]
        self.command("reopen", extra=["--reason", "業務追加"])
        self.command("decide", fields={**fields, "回答・決定内容": "対象日ごとの一意制約"})
        (self.project / "spec.md").write_bytes(b"revised")
        before = self.path.read_bytes()
        self.command("reflect", fields=PROOF, extra=["--evidence", "spec.md", "--if-revision", reviewed], ok=False)
        self.assertEqual(self.path.read_bytes(), before)
        latest = json.loads(self.command("show").stdout)["revision"]
        options = ["--evidence", "spec.md", "--if-revision", latest]
        self.command("reflect", fields=PROOF, extra=options)
        reflected = self.path.read_bytes()
        self.command("reflect", fields=PROOF, extra=options)
        self.assertEqual(self.path.read_bytes(), reflected)


if __name__ == "__main__":
    unittest.main()
