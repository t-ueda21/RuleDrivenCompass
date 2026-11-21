"""Check target matching against original documents and explicit reviewer evidence."""

import hashlib
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SCRIPTS = ROOT / "plugins/compass/skills/compass-setup/assets/compass/documents/scripts"
HEADING = "受け入れ条件（本番必須）"
COLUMN = "条件 ID・項目名"
MAP_HEADING = "## 試験対象IDの照合"
MAP_HEADER = "| 対象 ID | 上流資料 | 資料の版（SHA-256） | 該当箇所 | 照合状態 | 照合者 |"
MATCH = """
import json, sys
from pathlib import Path
from target_trace import match_targets
print(json.dumps(match_targets(Path.cwd(), **json.load(sys.stdin))))
"""


class TargetTraceTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.sources = {}

    def source(self, name, content):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        data = content.encode("utf-8") if isinstance(content, str) else content
        path.write_bytes(data)
        self.sources[name] = hashlib.sha256(data).hexdigest()
        return self.sources[name]

    def mapping(self, *rows, heading=MAP_HEADING, header=MAP_HEADER):
        lines = [heading, "", header, "|---|---|---|---|---|---|"]
        lines.extend("| " + " | ".join(row) + " |" for row in rows)
        (self.root / "review.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
        return "review.md"

    def match(self, targets, mapping=""):
        result = subprocess.run(
            ["uv", "run", "--with", "markdown-it-py==4.0.0", "python", "-B", "-c", MATCH],
            cwd=self.root, env={**os.environ, "PYTHONPATH": str(SCRIPTS), "PYTHONUTF8": "1"},
            input=json.dumps(dict(targets=targets, sources=self.sources, heading=HEADING,
                                  id_column=COLUMN, map_name=mapping)),
            capture_output=True, encoding="utf-8", timeout=45,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def test_standard_column_and_exact_custom_declarations_give_source_locations(self):
        self.source("standard.md", f"## {HEADING}\n\n| {COLUMN} | 備考 |\n|---|---|\n"
                    "| STD-1 保存 | 保存先 |\n| STD-2 更新 | 更新先 |\n")
        self.source("docs/custom.md", "# 原本\n\n受入条件の一覧\n\n- PIPE.2：2件を取り込む。\n")
        self.source("local.txt", "\ufeff起動条件\nSTART_7: 初期画面を表示する。\n")
        notes, problems = self.match(["START_7", "PIPE.2", "STD-1"])
        self.assertEqual(problems, [])
        self.assertEqual(set(notes), {"STD-1", "PIPE.2", "START_7"})
        for key, name, place in (("STD-1", "standard.md", HEADING),
                                 ("PIPE.2", "docs/custom.md", "5行"),
                                 ("START_7", "local.txt", "2行")):
            with self.subTest(key=key):
                for fragment in ("自動照合", name, place):
                    self.assertIn(fragment, notes[key])

    def test_prose_prefixes_examples_placeholders_and_ambiguous_declarations_stay_pending(self):
        self.source("custom.md", "# 独自要件\n\n本文に MENTION が登場する。\n"
                    "PREFIX-LONG: 起動する。\n\n````example\nFENCED: 例。\n```\n"
                    "NESTED: 閉じ区切りの前にある例。\n````\n\n"
                    "EMPTY:  \nTENTATIVE：未確認（審査待ち）\n"
                    "TWICE: 保存。\nTWICE: 削除。\n")
        self.source("appendix.pdf", b"%PDF-1.4\nNATIVE: appendix text.\n%%EOF")
        targets = ["MENTION", "PREFIX", "FENCED", "NESTED", "EMPTY", "TENTATIVE", "TWICE", "NATIVE"]
        notes, problems = self.match(targets)
        self.assertEqual(notes, {})
        for key in targets:
            with self.subTest(key=key):
                self.assertTrue(any(key in p and "手動照合待ち" in p for p in problems), problems)
        self.assertIn("--target-map", " ".join(problems))
        self.assertIn("custom.md", " ".join(problems))

    def test_standard_heading_and_id_column_cannot_be_overridden_by_mapping(self):
        version = self.source("standard.md", f"## {HEADING}\n\n| {COLUMN} | 備考 |\n|---|---|\n"
                              "| SRC-1 起動 | EXTRA |\n\nEXTRA: 本文だけにある。\n")
        notes, problems = self.match(["EXTRA"])
        self.assertEqual(notes, {})
        self.assertTrue(any("EXTRA" in p and HEADING in p for p in problems), problems)
        mapping = self.mapping(("EXTRA", "standard.md", version, "備考", "確認済み", "佐藤"))
        notes, problems = self.match(["EXTRA"], mapping)
        self.assertEqual(notes, {})
        self.assertTrue(any("EXTRA" in p and "標準" in p for p in problems), problems)

    def test_manual_evidence_identifies_the_original_version_location_and_reviewer(self):
        workbook = SCRIPTS.parents[1] / "workflow/phase/investigation/references/cost-estimate.xlsx"
        version = self.source("資料/原本.xlsx", workbook.read_bytes())
        text_version = self.source("other.txt", "利用条件は原本の第8項に従う。\n")
        self.sources[str(self.root / "資料/原本.xlsx")] = self.sources.pop("資料/原本.xlsx")
        self.source("standard.md", f"## {HEADING}\n\n| {COLUMN} |\n|---|\n| STD-1 起動 |\n")
        mapping = self.mapping(
            ("NEW-7", "資料/原本.xlsx", version, "見積!C12", "確認済み", "佐藤"),
            ("RULE_B", "other.txt", text_version, "第8項", "確認済み", "鈴木"),
            ("LATER", "other.txt", text_version, "第9項", "確認待ち", "鈴木"),
        )
        notes, problems = self.match(["STD-1", "NEW-7", "RULE_B"], mapping)
        self.assertEqual(problems, [])
        self.assertIn("自動照合", notes["STD-1"])
        for key, original, revision, place, reviewer in (
                ("NEW-7", "資料/原本.xlsx", version, "見積!C12", "佐藤"),
                ("RULE_B", "other.txt", text_version, "第8項", "鈴木")):
            for fragment in ("手動照合済み", original, revision, place, reviewer):
                self.assertIn(fragment, notes[key])

    def test_pending_unknown_stale_unregistered_incomplete_and_duplicate_rows_block_their_ids(self):
        name = "upstream.pdf"
        version = self.source(name, b"%PDF-1.4\n%%EOF")
        self.source("custom.txt", "PENDING: 既存の宣言。\n")
        rows = [
            ("PENDING", name, version, "p.2", "確認待ち", "田中"),
            ("UNKNOWN", name, version, "p.2", "要相談", "田中"),
            ("STALE", name, "1" * 64, "p.2", "確認済み", "田中"),
            ("UNREG", "missing.pdf", version, "p.2", "確認済み", "田中"),
            ("NOLOC", name, version, "-", "確認済み", "田中"),
            ("NOBY", name, version, "p.2", "確認済み", "未確認（担当調整中）"),
            ("DOUBLE", name, version, "p.2", "確認済み", "田中"),
            ("DOUBLE", name, version, "p.8", "確認待ち", "田中"),
        ]
        targets = sorted({row[0] for row in rows})
        notes, problems = self.match(targets, self.mapping(*rows))
        self.assertEqual(notes, {})
        for key in targets:
            self.assertTrue(any(key in problem for problem in problems), problems)

    def test_mapping_uses_the_exact_section_and_columns(self):
        version = self.source("upstream.pdf", b"%PDF-1.4\n%%EOF")
        row = ("A-1", "upstream.pdf", version, "p.2", "確認済み", "田中")
        for heading, header in (("### 試験対象IDの照合", MAP_HEADER),
                                (MAP_HEADING, MAP_HEADER.replace("照合者", "備考"))):
            with self.subTest(heading=heading, header=header):
                notes, problems = self.match(["A-1"], self.mapping(row, heading=heading, header=header))
                self.assertEqual(notes, {})
                self.assertTrue(any("A-1" in p for p in problems), problems)

    def test_hidden_inline_examples_and_comment_only_values_do_not_declare_an_id(self):
        self.source("memo.md", "構文の例は `sample\nIN_CODE: 仮の例。\nend`。\n"
                    "LIVE: 起動する。\nEMPTY_HTML: <!-- 後日記入 -->\n"
                    "補足 <!-- hidden\nIN_COMMENT: 廃止済み。\nend -->。\n")
        notes, problems = self.match(["IN_CODE", "IN_COMMENT", "EMPTY_HTML", "LIVE"])
        self.assertEqual(set(notes), {"LIVE"})
        self.assertIn("4行", notes["LIVE"])
        for key in ("IN_CODE", "IN_COMMENT", "EMPTY_HTML"):
            self.assertTrue(any(key in p for p in problems), problems)

    def test_hidden_html_declarations_cannot_authorize_a_selected_id(self):
        self.source("html.md", "仕様書の生成用<script>データ\nAC-01: 表示されない例。\n</script>\n\n"
                    "部門記録<span hidden>内部用\nAC-02: 表示されない条件。\n</span>\n\n"
                    "注釈<span hidden>\n\nAC-03: 別段落の非表示条件。\n\n</span>\n\n"
                    "AC-04: 公開した条件。\n")
        notes, problems = self.match(["AC-01", "AC-02", "AC-03", "AC-04"])
        self.assertEqual(set(notes), {"AC-04"})
        self.assertIn("15行", notes["AC-04"])
        for key in ("AC-01", "AC-02", "AC-03"):
            self.assertTrue(any(key in p and "手動照合待ち" in p for p in problems), problems)

    def test_malformed_manual_fields_do_not_confirm_a_selected_id(self):
        name = "upstream.pdf"
        version = self.source(name, b"%PDF-1.4\n%%EOF")
        mapping = self.mapping(
            ("BAD_WIDTH", name, version, "p.2", "確認済み", "田中", "確認待ち"),
            ("NO_PERSON", name, version, "p.2", "確認済み", "担当未定"),
            ("BAD_STATE", name, version, "p.2", "`確認済み", "田中"),
            ("GOOD", name, version, "p.2の A\\|B", "確認済み", "田中"),
        )
        notes, problems = self.match(["BAD_WIDTH", "NO_PERSON", "BAD_STATE", "GOOD"], mapping)
        self.assertEqual(set(notes), {"GOOD"})
        self.assertIn("A|B", notes["GOOD"])
        for key in ("BAD_WIDTH", "NO_PERSON", "BAD_STATE"):
            self.assertTrue(any(key in p for p in problems), problems)

    def test_absolute_path_confirms_only_an_explicitly_registered_original(self):
        with tempfile.TemporaryDirectory() as archive:
            original = Path(archive) / "顧客原本.pdf"
            unregistered = Path(archive) / "未登録の写し.pdf"
            version = self.source(str(original), b"%PDF-1.4\n%%EOF")
            unregistered.write_bytes(original.read_bytes())
            mapping = self.mapping(
                ("EXTERNAL", str(original), version, "p.6", "確認済み", "田中"),
                ("COPY", str(unregistered), version, "p.6", "確認済み", "田中"),
            )
            notes, problems = self.match(["EXTERNAL", "COPY"], mapping)
        self.assertEqual(set(notes), {"EXTERNAL"})
        self.assertIn(str(original), notes["EXTERNAL"])
        self.assertTrue(any("COPY" in p and "手動照合待ち" in p for p in problems), problems)

    def test_manual_review_requires_substantive_visible_location_and_reviewer(self):
        name = "Source.pdf"
        version = self.source(name, b"%PDF-1.4\n%%EOF")
        rows = []
        for index, placeholder in enumerate(("**未定**", "<!-- TODO -->", "[確認待ち](review.md)",
                                            "[___](review.md)", "[TBD。](review.md)")):
            rows.extend([
                (f"PERSON-{index}", name, version, "p.2", "確認済み", placeholder),
                (f"PLACE-{index}", name, version, placeholder, "確認済み", "佐藤"),
            ])
        rows.extend([
            ("ROLE", name, version, "p.2", "確認済み", "**照合者**"),
            ("EXAMPLE", name, version, "p.2", "確認済み", "実際の確認者名または識別子"),
            ("WHOLE", name, version, "**資料全体**", "確認済み", "佐藤"),
            ("PATH", f"**{name}**", version, "p.2", "確認済み", "佐藤"),
            ("HASH", name, f"**{version}**", "p.2", "確認済み", "佐藤"),
            ("REAL", name, version, "[受付表!C12](review.md)", "確認済み", "**佐藤 Y.**"),
        ])
        notes, problems = self.match([row[0] for row in rows], self.mapping(*rows))
        self.assertEqual(set(notes), {"REAL"})
        self.assertIn("受付表!C12", notes["REAL"])
        self.assertIn("佐藤 Y.", notes["REAL"])
        for target, *_ in rows[:-1]:
            self.assertTrue(any(target in p and "手動照合待ち" in p for p in problems), problems)

    def test_visible_target_id_blocks_pending_or_duplicate_rows_even_with_an_automatic_match(self):
        name = "original.txt"
        version = self.source(name, "AC-01: 受付。\nDUP: 更新。\nCase: 保存。\n")
        mapping = self.mapping(
            ("**AC-01**", name, version, "1行", "確認待ち", "佐藤"),
            ("DUP", name, version, "2行", "確認済み", "佐藤"),
            ("[DUP](review.md)", name, version, "2行", "確認済み", "鈴木"),
            ("**case**", name, version, "3行", "確認待ち", "鈴木"),
        )
        notes, problems = self.match(["AC-01", "DUP", "Case"], mapping)
        self.assertEqual(set(notes), {"Case"})
        self.assertIn("自動照合", notes["Case"])
        self.assertTrue(any("AC-01" in p and "確認待ち" in p for p in problems), problems)
        self.assertTrue(any("DUP" in p and "重複" in p for p in problems), problems)

    def test_unicode_separator_in_the_preamble_does_not_hide_the_pending_row(self):
        name = "original.txt"
        version = self.source(name, "AC-01: 受付。\n")
        mapping = self.mapping(("AC-01", name, version, "1行", "確認待ち", "佐藤"))
        path = self.root / mapping
        path.write_text("# 受付\u2028条件\n\n" + path.read_text(encoding="utf-8"), encoding="utf-8")
        notes, problems = self.match(["AC-01"], mapping)
        self.assertEqual(notes, {})
        self.assertTrue(any("AC-01" in p and "確認待ち" in p for p in problems), problems)

    def test_section_hold_blocks_an_old_approved_row_but_guide_examples_do_not(self):
        name = "Source.pdf"
        version = self.source(name, b"%PDF-1.4\n%%EOF")
        mapping = self.mapping(("A", name, version, "p.2", "確認済み", "佐藤"))
        path = self.root / mapping
        table = path.read_text(encoding="utf-8")
        guide = ("保留（理由）と記録する場合は、確認対象も記す（記入例）。\n\n"
                 "> 記入例は「保留（元資料を再確認中）」。\n\n```text\n保留（記入例）\n```\n")
        path.write_text(table.replace(MAP_HEADING, f"{MAP_HEADING}\n\n{guide}"), encoding="utf-8")
        notes, problems = self.match(["A"], mapping)
        self.assertEqual(problems, [])
        self.assertIn("手動照合済み", notes["A"])
        instructions = path.read_text(encoding="utf-8")
        for status in ("保留（元資料を再確認中）", "保留（元資料を再確認中（第2版））"):
            with self.subTest(status=status):
                path.write_text(instructions + f"\n{status}\n", encoding="utf-8")
                notes, problems = self.match(["A"], mapping)
                self.assertEqual(notes, {})
                self.assertTrue(any("A" in p and "元資料を再確認中" in p for p in problems), problems)


if __name__ == "__main__":
    unittest.main()
