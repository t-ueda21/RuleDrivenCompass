"""Exercise the ledger and the content check used when crossing a decision deadline."""

import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest
from zipfile import ZipFile


SCRIPTS = Path(__file__).resolve().parents[1] / "plugins/compass/skills/compass-setup/assets/compass/documents/scripts"
sys.path.insert(0, str(SCRIPTS))
import issue_log


class DecisionContentsTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.target = "design.md#再試行"
        self.decision = "最大3回、間隔1秒"

    def file(self, name, text):
        path = self.root / name
        path.parent.mkdir(exist_ok=True, parents=True)
        path.write_text(text, encoding="utf-8")
        return path

    def completed(self, *paths, target=None, decision=None, phase="detailed-design"):
        return {"課題 ID": "Q-001", "作業 ID": "w", "判定工程": phase, "判定時点": "完了前",
                "状態": "完了", "確認事項": "再試行", "回答・決定内容": decision or self.decision,
                "反映先": target or self.target, "反映確認・証跡": "担当者が最大3回、間隔1秒の反映を確認",
                "確認版": json.dumps({p.relative_to(self.root).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
                                  for p in paths})}

    def test_matching_sha_and_claim_cannot_replace_missing_values_in_any_phase(self):
        doc = self.file("design.md", "# 設計書\n\n## 再試行\n\n再試行する。\n")
        for phase in issue_log.PHASES:
            with self.subTest(phase=phase):
                self.assertTrue(issue_log.reflection_problems(self.root, self.completed(doc, phase=phase)))

    def test_reads_both_declared_values_in_the_design_section(self):
        for content in ("最大30回、間隔1秒", "最大3回、間隔10秒", "最大3回", "最大3回、間隔1ミリ秒",
                        "最大3回、間隔1秒は不採用", "最大3回、間隔1秒\n最大30回、間隔10秒"):
            with self.subTest(content=content):
                doc = self.file("design.md", "# 設計書\n## 再試行\n" + content)
                self.assertTrue(issue_log.reflection_problems(self.root, self.completed(doc)))
        doc = self.file("design.md", "# 設計書\n## 再試行\n| 項目 | 仕様 |\n| --- | --- |\n| 最大 | 3回 |\n| 間隔 | 1秒 |\n")
        self.assertEqual(issue_log.reflection_problems(self.root, self.completed(doc)), [])

    def test_ignores_quotes_comments_history_examples_and_later_sections(self):
        body = ("# 設計書\n## 再試行\n再試行する。\n> 最大3回、間隔1秒\n"
                "\n<!-- 最大3回、間隔1秒 -->\n    最大3回、間隔1秒\n\n"
                "```text\n最大3回、間隔1秒\n```\n### 記入例\n最大3回、間隔1秒\n"
                "## 再試行の変更履歴\n最大3回、間隔1秒\n## 採用判断一覧\n最大3回、間隔1秒\n"
                "## 監視\n最大3回、間隔1秒\n")
        doc = self.file("design.md", body)
        self.assertTrue(issue_log.reflection_problems(self.root, self.completed(doc)))
        pasted = self.file("issues.md", "# 課題管理表\n## 再試行\n最大3回、間隔1秒")
        self.assertTrue(issue_log.reflection_problems(self.root, self.completed(pasted, target="issues.md#再試行")))

    def test_wrong_file_missing_second_definition_and_reference_only_rows(self):
        doc = self.file("design.md", "# 設計書\n## 仕様\n| ID | 内容 | 関連 |\n| --- | --- | --- |\n"
                        "| D-1 | 最大3回、間隔1秒 | D-2 |\n")
        other = self.file("copy.md", "## 再試行\n最大3回、間隔1秒")
        self.assertTrue(issue_log.reflection_problems(self.root, self.completed(doc, other)))
        self.assertTrue(issue_log.reflection_problems(self.root, self.completed(doc, target="D-1・D-2")))
        self.assertEqual(issue_log.reflection_problems(self.root, self.completed(doc, target="詳細設計 D-1")), [])
        with doc.open("a", encoding="utf-8") as out:
            out.write("| D-2 | 最大3回、間隔1秒 | D-1 |\n")
        self.assertEqual(issue_log.reflection_problems(self.root, self.completed(doc, target="D-1・D-2")), [])

    def test_deferred_outcomes_and_positive_status_are_not_approved_values(self):
        for label in ("保留", "判断保留（予算確認後）", "確認済み", "最大3回、間隔は検討中"):
            doc = self.file("design.md", "## 再試行\n" + label)
            with self.subTest(label=label):
                self.assertTrue(issue_log.reflection_problems(self.root, self.completed(doc, decision=label)))

    def test_matching_heading_still_checks_every_assignment_to_that_field(self):
        for body, matches in (("通知先=経理部\n通知先=全社", False), ("通知先=全社\n通知先=経理部", False),
                              ("通知先=経理部\n通知先=経理部\n問い合わせ先=全社", True)):
            with self.subTest(body=body):
                doc = self.file("design.md", "## 通知先\n" + body)
                old = self.completed(doc, target="design.md#通知先", decision="通知先=経理部")
                self.assertEqual(not issue_log.reflection_problems(self.root, old), matches)

    def test_actual_values_in_utf16_and_utf32_with_bom(self):
        doc = self.root / "design.md"
        for encoding in ("utf-16", "utf-32"):
            with self.subTest(encoding=encoding):
                doc.write_bytes("## 再試行\n最大3回、間隔1秒。".encode(encoding))
                self.assertEqual(issue_log.reflection_problems(self.root, self.completed(doc)), [])

    def test_rechecks_a_legacy_complete_record_against_the_available_original_customer_reply(self):
        doc = self.file("design.md", "## 通知設定\n通知先=全社")
        row = {**self.completed(doc, target="design.md#通知設定", decision="通知先=全社"), "判断区分":"顧客判断"}
        event = {"操作":"決定", "判断区分":"顧客判断", "回答・決定内容":"通知先=全社",
                 "操作理由":"当日の返信　回答原文「通知先=経理部」"}
        self.assertTrue(issue_log.reflection_problems(self.root, row, decision_event=event))
        event["操作理由"] = "当日の返信　回答原文「通知先は全社でお願いします。」"
        self.assertEqual(issue_log.reflection_problems(self.root, row, decision_event=event), [])

    def test_code_and_json_bindings_cover_the_approved_decision(self):
        code = self.file("retry.py", "# MAX_RETRIES = 30\nMAX_RETRIES: int = 3\n")
        config = self.file("config.json", '{"retry":{"interval_seconds":1},"example":{"interval_seconds":10}}')
        decision = "MAX_RETRIES=3、interval_seconds=1"
        target = "retry.py#MAX_RETRIES ← MAX_RETRIES=3\nconfig.json#/retry/interval_seconds ← interval_seconds=1"
        def problems(binding):
            return issue_log.reflection_problems(self.root, self.completed(code, config, target=binding, decision=decision))
        self.assertEqual(problems(target), [])
        for wrong in (target.splitlines()[0], target.replace("interval_seconds=1", "interval_seconds=10"),
                      target.replace("#/retry/", "#/example/"), target.replace("retry.py#", "../retry.py#")):
            self.assertTrue(problems(wrong))
        self.file("retry.py", '"""MAX_RETRIES = 3"""\nMAX_RETRIES = 30\n')
        self.assertTrue(problems(target))

    def test_excel_reads_original_visible_cell_not_another_sheet_or_formula_cache(self):
        path = self.root / "settings.xlsx"
        def save(target_cell):
            with ZipFile(path, "w") as book:
                book.writestr("xl/workbook.xml", '<workbook xmlns:r="r"><sheets><sheet name="通信" r:id="rId2"/>'
                              '<sheet name="変更履歴" r:id="rId1"/></sheets></workbook>')
                book.writestr("xl/_rels/workbook.xml.rels", '<Relationships><Relationship Id="rId1" Target="worksheets/sheet1.xml"/>'
                              '<Relationship Id="rId2" Target="worksheets/sheet2.xml"/></Relationships>')
                for i, cell in ((1, '<c r="B3"><v>1</v></c>'), (2, target_cell)):
                    book.writestr(f"xl/worksheets/sheet{i}.xml", f'<worksheet><sheetData><row r="3">{cell}</row></sheetData></worksheet>')
        def problems():
            return issue_log.reflection_problems(self.root, self.completed(path, decision="間隔=1秒",
                target="settings.xlsx#通信!B3 ← 間隔=1秒"))
        save('<c r="B3" t="inlineStr"><is><t>1秒</t></is></c>')
        self.assertEqual(problems(), [])
        for cell in ('<c r="B3" t="inlineStr"><is><t>10秒</t></is></c>',
                     '<c r="B4" t="inlineStr"><is><t>1秒</t></is></c>',
                     '<c r="B3" t="str"><f>IF(A1,"1秒","10秒")</f><v>1秒</v></c>'):
            save(cell)
            self.assertTrue(problems())

    def test_unreadable_binary_requires_inspectable_review_of_original(self):
        path = self.root / "screen.bin"
        path.write_bytes(b"\0\xff\x01")
        problems = issue_log.reflection_problems(self.root, self.completed(path, target="screen.bin#画面"))
        self.assertTrue(problems)
        self.assertIn("screen.bin", " ".join(problems))

    def test_section_subject_can_prefix_an_approved_quantity(self):
        doc = self.file("design.md", "## 再試行\n再試行は最大3回、間隔は1秒。")
        self.assertEqual(issue_log.reflection_problems(self.root, self.completed(doc)), [])
        self.file("design.md", "## 再試行\n最大3回、間隔は1秒。")
        self.assertEqual(issue_log.reflection_problems(self.root, self.completed(doc, decision="再試行は最大3回、間隔1秒")), [])

    def test_quantities_in_a_concrete_normative_sentence_need_no_copy_of_approved_wording(self):
        decision = "最大3回、1秒間隔"
        def problems(sentence):
            doc = self.file("design.md", "## 再試行仕様\n" + sentence)
            return issue_log.reflection_problems(self.root, self.completed(doc, target="design.md#再試行仕様", decision=decision))
        self.assertEqual(problems("予約APIのタイムアウト時は最大3回、1秒間隔で再試行する。"), [])
        self.assertEqual(problems("再試行の上限回数は3回。再試行間隔は1秒。"), [])
        self.assertEqual(problems("最大3回、間隔は1s。"), [])
        for statement in ("予約APIのタイムアウト時は最大30回、1秒間隔で再試行する。",
                          "予約APIのタイムアウト時は最大3回、10秒間隔で再試行する。",
                          "予約APIのタイムアウト時は最大3回、1ミリ秒間隔で再試行する。",
                          "予約APIのタイムアウト時は最大3回、1秒間隔で再試行しない。",
                          "最大3回、1秒間隔で再試行する案と、最大30回、10秒間隔の案を比較する。",
                          "最大3回、1秒間隔で監視する。",
                          "最大3回、1秒間隔で再試行する。監視APIの失敗時は最大30回、10秒間隔で再試行する。"):
            with self.subTest(statement=statement):
                self.assertTrue(problems(statement))

    def test_literal_product_status_can_be_an_approved_field_but_deferral_cannot(self):
        doc = self.file("design.md", "## 注文仕様\n初期状態=保留")
        self.assertEqual(issue_log.reflection_problems(self.root, self.completed(doc,
            target="design.md#注文仕様", decision="初期状態=保留")), [])
        for label in ("決定は後日", "別途検討", "次工程に持ち越し", "保留中"):
            self.file("design.md", "## 注文仕様\n" + label)
            self.assertTrue(issue_log.reflection_problems(self.root, self.completed(doc,
                target="design.md#注文仕様", decision=label)))

    def test_mixed_numeric_and_result_fields_in_one_normative_sentence(self):
        target = "design.md#再試行仕様"
        decision = "上限回数=3回、再試行間隔=1秒、上限到達時=受付失敗。"
        def event(op, fields, evidence=()):
            return issue_log.apply_event(self.root, op, "Q-001", "設計担当", None, "", fields, evidence)
        event("register", {"作業 ID":"retry", "発生フェーズ":"基本設計", "確認事項":"再試行の上限・間隔・到達時の結果",
                           "判断区分":"開発判断", "決定責任者":"設計担当", "判定工程":"detailed-design", "判定時点":"完了前"})
        event("decide", {"回答・決定内容":decision, "判断根拠・参照先":"予約APIの受付仕様", "反映先":target})
        slots = ["上限回数は3回", "再試行間隔は1秒", "上限到達時は受付失敗"]
        sentence = "、".join(slots)
        for wrong in [*["、".join(s for s in slots if s != omitted) for omitted in slots],
                      sentence.replace("3回", "30回"), sentence.replace("1秒", "10秒"),
                      sentence.replace("受付失敗", "受付成功"), sentence + "とはしない",
                      sentence + "の案と、上限回数は30回、再試行間隔は10秒の案を比較する",
                      sentence + "、または上限回数は30回",
                      sentence + "、採用判断は保留", sentence + "、採用判断は却下"]:
            with self.subTest(wrong=wrong), self.assertRaises(ValueError):
                self.file("design.md", "## 再試行仕様\n" + wrong + "。")
                event("reflect", {"反映確認・証跡":"設計書の上限・間隔・受付結果を照合"}, ["design.md"])
        self.file("design.md", "## 再試行仕様\n" + sentence + "。")
        row = event("reflect", {"反映確認・証跡":"設計書の上限・間隔・受付結果を照合"}, ["design.md"])
        self.assertEqual(row["状態"], "完了")

    def test_nonoperative_blocks_and_pending_sections_do_not_supply_real_values(self):
        for text in ("> 引用文\n最大3回、間隔1秒。", "<pre>\n最大3回、間隔1秒。\n</pre>",
                     "例：最大3回、間隔1秒。", "### 決定事項\n最大3回、間隔1秒。",
                     "最大3回、間隔1秒。\n状態：判断保留", "値は旧案。最大3回、間隔1秒。"):
            with self.subTest(text=text):
                doc = self.file("design.md", "## 再試行\n" + text)
                self.assertTrue(issue_log.reflection_problems(self.root, self.completed(doc)))

    def test_explicit_native_field_cannot_be_satisfied_by_an_unrelated_constant_or_example(self):
        code = self.file("retry.py", "MAX_RETRIES = 30\nMAX_GUESTS = 3\n")
        config = self.file("config.json", '{"examples":{"MAX_RETRIES":3},"MAX_RETRIES":30}')
        for name in ("retry.py#MAX_GUESTS", "config.json#/examples/MAX_RETRIES"):
            with self.subTest(name=name):
                row = self.completed(code, config, decision="MAX_RETRIES=3", target=name + " ← MAX_RETRIES=3")
                self.assertTrue(issue_log.reflection_problems(self.root, row))

    def test_ledger_input_or_review_transcript_cannot_be_used_as_the_json_source(self):
        saved = self.file("reflection.json", '{"回答・決定内容":"受付順","判断根拠・参照先":"会議の返信"}')
        self.assertTrue(issue_log.reflection_problems(self.root, self.completed(saved,
            target="reflection.json#/回答・決定内容", decision="受付順")))

    def test_native_numeric_setting_compares_the_number_and_rejects_a_quoted_string(self):
        for source, matches in (('{"limit":3.0}', True), ('{"limit":"3"}', False), ('{"limit":30}', False)):
            with self.subTest(source=source):
                config = self.file("config.json", source)
                errors = issue_log.reflection_problems(self.root, self.completed(config, decision="limit=3",
                    target="config.json#/limit"))
                self.assertEqual(not errors, matches)

    def test_partial_customer_quote_cannot_be_replaced_by_the_recorders_full_decision(self):
        issue_log.apply_event(self.root, "register", "Q-001", "受付担当", None, "", {"作業 ID": "w",
            "発生フェーズ": "調査", "確認事項": "再試行", "判断区分": "顧客判断", "決定責任者": "担当役員",
            "判定工程": "investigation", "判定時点": "完了前"}, [])
        for reply in ("保留", "最大3回、間隔は検討中", "最大30回、間隔1秒", "最大3回。"):
            with self.subTest(reply=reply), self.assertRaises(ValueError):
                issue_log.apply_event(self.root, "decide", "Q-001", "受付担当", None, "",
                    {"確認先": "担当役員", "回答・決定内容": self.decision, "判断根拠・参照先": "本日の返信"},
                    [], answer_quote=reply)
        current, history = issue_log.read_ledger(self.root / issue_log.LEDGER)
        self.assertEqual((current[0]["状態"], len(history)), ("未照会", 1))

    def test_explicit_reply_respects_negation_selection_and_existing_field_names(self):
        from decision_contents import check_answer_quote
        for decision, quote in (("通知先=経理部", "通知先を経理部にしてください。"),
                                ("通知先=経理部", "通知先は全社ではなく経理部です。"),
                                ("通知先=経理部", "経理部への通知をお願いします。"),
                                ("上限回数=30回", "上限は3回ではなく30回です。")):
            with self.subTest(quote=quote):
                check_answer_quote(decision, quote)
        for decision, quote in (("最大3回、間隔1秒", "最大3回ではありません。間隔1秒です。"),
                                ("通知先=全社", "通知先は全社ではなく経理部です。"),
                                ("台帳 ID2=全社", "経理部でお願いします。"),
                                ("通知先=経理部、送信=有効", "通知先=経理部、送信は未定です。")):
            with self.subTest(quote=quote), self.assertRaises(ValueError):
                check_answer_quote(decision, quote)

    def test_rechecking_a_completed_issue_does_not_return_a_false_success_or_mutate_history(self):
        def event(op, fields, evidence=(), opid=""):
            return issue_log.apply_event(self.root, op, "Q-001", "開発担当", None, "", fields, evidence, opid)
        event("register", {"作業 ID": "w", "発生フェーズ": "調査", "確認事項": "再試行", "判断区分": "開発判断",
                           "決定責任者": "開発担当", "判定工程": "detailed-design", "判定時点": "完了前"})
        event("decide", {"反映先": self.target, "回答・決定内容": self.decision, "判断根拠・参照先": "設計会議"})
        self.file("design.md", "## 再試行\n最大3回、間隔1秒")
        fields = {"反映確認・証跡": "回数と間隔を仕様と照合"}
        event("reflect", fields, ["design.md"], "check")
        before = issue_log.read_ledger(self.root / issue_log.LEDGER)
        self.file("design.md", "## 再試行\n再試行する")
        with self.assertRaises(ValueError):
            event("reflect", fields, ["design.md"], "check")
        self.assertEqual(issue_log.read_ledger(self.root / issue_log.LEDGER), before)
        self.file("design.md", "## 再試行\n最大3回、間隔1秒。\n")
        event("reflect", fields, ["design.md"], "refresh")
        _, history = issue_log.read_ledger(self.root / issue_log.LEDGER)
        self.assertEqual([e["操作"] for e in history], ["登録", "決定", "反映", "反映"])

    def test_reflect_rolls_back_and_preserves_registered_target_when_wrong(self):
        def event(op, fields, evidence=()):
            return issue_log.apply_event(self.root, op, "Q-001", "開発担当", "2026-11-22", "", fields, evidence)
        event("register", {"作業 ID": "w", "発生フェーズ": "調査", "確認事項": "再試行", "判断区分": "開発判断",
                           "決定責任者": "開発担当", "判定工程": "detailed-design", "判定時点": "完了前"})
        event("decide", {"反映先": self.target, "回答・決定内容": self.decision, "判断根拠・参照先": "障害時の仕様"})
        self.file("design.md", "## 再試行\n再試行する。")
        self.file("copy.md", "## 再試行\n最大3回、間隔1秒")
        before = issue_log.read_ledger(self.root / issue_log.LEDGER)
        with self.assertRaises(ValueError):
            event("reflect", {"反映確認・証跡": "仕様で条件を確認"}, ["design.md"])
        with self.assertRaises(ValueError):
            event("reflect", {"反映先": "copy.md#再試行", "反映確認・証跡": "転記"}, ["copy.md"])
        self.assertEqual(issue_log.read_ledger(self.root / issue_log.LEDGER), before)
        self.file("design.md", "## 再試行\n最大3回、間隔1秒")
        self.assertEqual(event("reflect", {"反映確認・証跡": "再試行仕様と一致"}, ["design.md"])["状態"], "完了")


if __name__ == "__main__":
    unittest.main()
