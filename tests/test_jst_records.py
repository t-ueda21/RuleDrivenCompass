"""Japanese calendar dates and minute-resolution times in the public RDC records."""

import hashlib
import json
import sqlite3
import sys
import unittest
from contextlib import closing
from datetime import date, datetime, timedelta, timezone
from unittest.mock import patch

import test_external_readiness as external
import test_first_results as history


sys.path.insert(0, str(history.GATE.parent))


class JapanTimeTests(unittest.TestCase):
    def test_explicit_offsets_local_timestamps_and_dates_keep_their_precision(self):
        import rdc_dates

        for value, expected in (
            ("2026-12-31T15:00:59.999999Z", "2027/01/01 00:00"),
            ("2026-12-31T14:59:59.9+00:00", "2026/12/31 23:59"),
            ("2026-01-01T02:05:40+11:30", "2025/12/31 23:35"),
            ("2026-11-22T23:55:04-0330", "2026/11/23 12:25"),
            ("2026-11-22T01:05:59+09", "2026/11/22 01:05"),
            ("2026-11-22 16:02:30 UTC", "2026/11/23 01:02"),
            ("2026-11-22 16:02:30 JST", "2026/11/22 16:02"),
            ("2026/11/22 01:05", "2026/11/22 01:05"),
            ("2026-11-22 01:05:59", "2026/11/22 01:05"),
            (datetime(2026, 11, 22, 15, 5, tzinfo=timezone.utc), "2026/11/23 00:05"),
            (datetime(2026, 11, 22, 15, 5), "2026/11/22 15:05"),
            (date(2024, 2, 29), "2024/02/29"),
            ("2024-02-29", "2024/02/29"),
            ("", ""), (None, ""), ("—", "—"), ("レビュー 2026-11-22", "レビュー 2026-11-22"),
        ):
            with self.subTest(value=value):
                self.assertEqual(rdc_dates.display_datetime(value), expected)
        self.assertEqual(rdc_dates.display_date("2026-12-31T15:00:30Z"), "2027/01/01")
        self.assertEqual(rdc_dates.display_date("受注レビューまで"), "受注レビューまで")
        for day in ("2024/02/29", "2024-02-29", date(2024, 2, 29)):
            self.assertEqual(rdc_dates.iso_date(day), "2024-02-29")
        for invalid in ("2023/02/29", "2026-11/22", "2026/1/1", "20260101", "期限未定",
                        "2026/11/22 00:00", datetime(2026, 11, 22)):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                rdc_dates.iso_date(invalid)

    def test_readiness_changes_at_tokyo_midnight_and_keeps_equivalent_dates_on_one_revision(self):
        import rdc_dates
        import readiness

        fixture = external.ExternalReadinessTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        clock = datetime(2026, 11, 22, 14, 59, 59, tzinfo=timezone.utc)

        class FixedDateTime(datetime):
            @classmethod
            def now(cls, tz=None):
                return clock.astimezone(tz) if tz is not None else clock.replace(tzinfo=None)

        row = fixture.resource(checked_on="2026/11/22", valid_until="2026/11/22")

        def write_inventory(entry):
            fixture.inventory.write_text(json.dumps({"work_id": "W", "resources": [entry]}), encoding="utf-8")

        with patch.object(rdc_dates, "datetime", FixedDateTime), closing(sqlite3.connect(":memory:")) as conn:
            self.assertEqual(rdc_dates.jst_today(), date(2026, 11, 22))
            write_inventory(row)
            readiness.register(conn, fixture.root, "W", fixture.inventory, "担当者")

            def check():
                return readiness.Review.read(fixture.root, "W", conn).assess(history.PHASE, "case", "C1")

            self.assertEqual(check().problems, [])
            write_inventory({**row, "checked_on": "2026-11-22", "valid_until": "2026-11-22"})
            self.assertEqual(check().problems, [])
            readiness.register(conn, fixture.root, "W", fixture.inventory, "担当者")
            self.assertEqual(check().versions, {"EXT-1": 1})
            clock += timedelta(seconds=1)
            self.assertEqual(rdc_dates.jst_today(), date(2026, 11, 23))
            self.assertIn("有効期限", " ".join(check().problems))
            write_inventory({**row, "checked_on": "2026/11/23", "valid_until": "2026/11/24"})
            readiness.register(conn, fixture.root, "W", fixture.inventory, "担当者")
            self.assertEqual(check().problems, [])
            write_inventory({**row, "checked_on": "2026/11/24", "valid_until": "2026/11/24"})
            with self.assertRaisesRegex(ValueError, "将来"):
                readiness.register(conn, fixture.root, "W", fixture.inventory, "担当者")

    def test_date_fields_convert_only_dates_in_prose_and_allow_reversible_token_annotations(self):
        import rdc_dates

        self.assertEqual(rdc_dates.display_date_field("要件定義レビューまで（資料の日付は 2026-11-28）"),
                         "要件定義レビューまで（資料の日付は 2026/11/28）")
        self.assertEqual(rdc_dates.display_date_field("2026-11-22T16:02:30Zまでに"), "2026/11/23 01:02までに")
        match = rdc_dates.DATE_TOKEN.search("締切は2026-11-22T16:02:30Zまでに")
        self.assertEqual((match.group(), match["clock"], match["zone"]),
                         ("2026-11-22T16:02:30Z", "T16:02:30", "Z"))
        self.assertEqual(rdc_dates.display_date_field("v3 / 2026-11-22 16:02:30 完了", utc_if_unspecified=True),
                         "v3 / 2026/11/23 01:02 完了")
        self.assertEqual(rdc_dates.display_date_field("2026-11-22 16:02:30-04:00", utc_if_unspecified=True),
                         "2026/11/23 05:02")
        for original in (
            "https://host.test/events/2026-11-22?date=2027-01-01",
            "https://host.test/?期限は2026-11-22まで",
            r"C:\契約\期限2026-11-22版",
            "docs/期限2026-11-22版", "2026-11-22.json", "2026-11-22 16:02:30Z.log",
            "v2026-11-22", "release-2026-11-22-2",
        ):
            with self.subTest(original=original):
                self.assertEqual(rdc_dates.display_date_field(original), original)
        noted = []

        def annotate(original, formatted):
            noted.append((original, formatted))
            return "[" + formatted + "]"

        text = "2026-11-22 から 2026-11-23T14:05:07Z まで（参照 https://example.test/2027-01-01）"
        self.assertEqual(rdc_dates.display_date_field(text, format_token=annotate),
                         "[2026/11/22] から [2026/11/23 23:05] まで（参照 https://example.test/2027-01-01）")
        self.assertEqual(noted, [("2026-11-22", "2026/11/22"), ("2026-11-23T14:05:07Z", "2026/11/23 23:05")])

    def test_old_and_current_trial_sheets_check_exact_runs_and_counts(self):
        fixture = history.FirstResultTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        fixture.start()
        fixture.plan()
        database = fixture.root / ".compass/records/phase-gates.sqlite3"
        raw_times = ["2026-12-31T15:00:05.123456+00:00", "2026-12-31T15:00:58.654321+00:00"]
        decision_time = "2026-12-31T15:01:04.432187+00:00"
        with closing(sqlite3.connect(database)) as conn, conn:
            plan = json.loads(conn.execute("SELECT data FROM test_plans").fetchone()[0])
            gate = json.loads(conn.execute("SELECT value FROM phase_gates").fetchone()[0])
            gate["updated"] = raw_times[0]
            conn.execute("UPDATE phase_gates SET value=?", (json.dumps(gate),))
            for case, stamp in zip(("C1", "C2"), raw_times):
                start = {"at": stamp, "version": "v1", "reason": "", "operation": "記録の照合", "blocked": False,
                         "case": plan["cases"][case], "baseline": {**plan["baseline"], **gate["inputs"]},
                         "target_inputs": list(gate["inputs"]), "target_check": gate["target_checks"]["T1"],
                         "command": None, "ordinal": 1}
                conn.execute("INSERT INTO test_attempts(work_id,phase,case_id,data) VALUES (?,?,?,?)",
                             ("W", history.PHASE, case, json.dumps(start)))
        status = fixture.call("status")[1]
        self.assertIn("2027/01/01 00:00", status)
        self.assertNotIn(raw_times[0], status)
        for run in ("RUN-000001", "RUN-000002"):
            fixture.result(run)
        with closing(sqlite3.connect(database)) as conn, conn:
            review = {"at": decision_time, "outcome": "合格", "reason": "元の記録を照合"}
            conn.execute("INSERT INTO test_reviews(run,data) VALUES (?,?)", (1, json.dumps(review)))
        rendered = history.sections(fixture.report())
        trial_table = rendered[history.GENERATED[0]]
        rows = history.table_records(trial_table)
        self.assertEqual([r["実行 ID"] for r in rows], ["RUN-000001", "RUN-000002"])
        self.assertEqual([r["実施日時"] for r in rows], ["2027/01/01 00:00"] * 2)
        self.assertIn("再判定 2027/01/01 00:01 合格", trial_table)
        for stage in ("初回", "最終"):
            self.assertIn(f"| {stage} | 2 | 2 | 0 | 0 | 0 | 0 | 0 |", rendered[history.GENERATED[2]])
        fixture.document(history.PHASE, ["C1", "C2"], rendered, "RUN-000001")
        fixture.finish()

        def submit(table, expected):
            fixture.document(history.PHASE, ["C1", "C2"], {**rendered, history.GENERATED[0]: table}, "RUN-000001")
            return fixture.finish(expected=expected)[1]

        legacy = trial_table.replace("2027/01/01 00:00", raw_times[0], 1).replace("2027/01/01 00:00", raw_times[1], 1)
        legacy = legacy.replace("2027/01/01 00:01", decision_time)
        submit(legacy, 0)
        self.assertIn("試験台帳", submit(legacy.replace(raw_times[0], raw_times[1]), 1))
        self.assertIn("試験台帳", submit(legacy.replace(".432187", ".432188"), 1))
        self.assertIn("試験台帳", submit(trial_table.replace("00:01", "00:02"), 1))
        submit(legacy.replace(raw_times[1], "2027/01/01 00:00"), 0)
        with closing(sqlite3.connect(database)) as conn:
            stored = [json.loads(data)["at"] for data, in conn.execute("SELECT data FROM test_attempts ORDER BY id")]
            self.assertEqual(stored, raw_times)
            saved_review = conn.execute("SELECT data FROM test_reviews").fetchone()[0]
            self.assertEqual(json.loads(saved_review)["at"], decision_time)
            for data, in conn.execute("SELECT data FROM test_results"):
                record = json.loads(data)
                self.assertEqual(hashlib.sha256((fixture.root / record["log"]).read_bytes()).hexdigest(), record["hash"])

    def test_automatic_log_header_uses_japan_time_and_preserves_child_output(self):
        fixture = history.FirstResultTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)
        fixture.start()
        fixture.plan()
        fixture.call("test-run", "--phase", history.PHASE, "--case-id", "C1", "--version", "v1", "--",
                     sys.executable, "-c", "print('recorded by the app at 2001-01-01T00:00:00Z')")
        with closing(sqlite3.connect(fixture.root / ".compass/records/phase-gates.sqlite3")) as conn:
            stamp = json.loads(conn.execute("SELECT data FROM test_attempts").fetchone()[0])["at"]
            result = json.loads(conn.execute("SELECT data FROM test_results").fetchone()[0])
        local = datetime.fromisoformat(stamp).astimezone(timezone(timedelta(hours=9)))
        header, child, *_ = (fixture.root / result["log"]).read_text(encoding="utf-8").splitlines()
        self.assertTrue(header.startswith(local.strftime("%Y/%m/%d %H:%M") + " "), header)
        self.assertEqual(child, "recorded by the app at 2001-01-01T00:00:00Z")
        self.assertRegex(stamp, r"T\d\d:\d\d:\d\d\.\d{6}\+00:00$")


if __name__ == "__main__":
    unittest.main()
