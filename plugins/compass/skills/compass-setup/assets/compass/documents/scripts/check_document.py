# /// script
# requires-python = ">=3.10"
# dependencies = ["markdown-it-py==4.0.0", "pillow>=10.4,<14"]
# ///
"""Check the recorded fields of a completed RDC Markdown phase document."""

import argparse
import re
import sys
from collections import Counter, defaultdict
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

from markdown_it import MarkdownIt
from markdown_it.rules_block.table import escapedSplit
from markdown_it.tree import SyntaxTreeNode

import design_files as design
from gate_snapshot import InlineHTMLText, PLACEHOLDERS, SCREEN_REVIEW, STATUS_LABELS, cell_error, digest, recorded_status
from rdc_dates import iso_date


PHASE_DIR = Path(__file__).resolve().parents[2] / "workflow" / "phase"
MARKDOWN = MarkdownIt("commonmark").enable("table")
MODE_LABELS = {"本番必須": "production", "試作必須": "poc"}
SECTION_LABEL = re.compile(r"（(必須|本番必須|試作必須|補足)）$")
TEST_OUTCOMES = ("合格", "不合格", "判定不能", "実施不能")
# Match the entire value. A product rule such as 「審査中は保留と表示する」 is a real outcome.
DEFERRED_VALUE = re.compile(
    r"(?:(?:[^。！？、,;；（）()\n]{1,80}?(?:は|[:：]))\s*)?"
    r"(?:(?:未決定|未決|検討中|調整中|協議中|保留中|未決着|TBC)"
    r"|(?:決定|確定|確認|検討)(?:は|を)(?:後日|後ほど|別途)"
    r"|(?:後日|後ほど|別途|(?:次の?工程|次フェーズ|後工程|次回)(?:に|で|へ)?)"
    r"(?:改めて|別途)?(?:決定|確定|確認|検討|調整|協議|判断|対応|先送り|持ち越[しす]|引き?継[ぎぐ])"
    r"|(?:必要に応じて|適宜)(?:対応|検討|判断|調整))"
    r"(?:する(?:予定)?|します|予定|とする)?(?:[（(][^（）()]*[）)])?[。．.]?", re.I)
CASE = "ケース ID・項目名"
CASE_SECTION = "試験ケース（必須）"
RUN_SECTION = "実行結果（必須）"
TEST_CONTENT = ("前提", "手順", "期待結果")
LEGACY_CASE_CONTENT = {
    "詳細設計の仕様 ID・項目名": ("前提・入力", "試験手順・コードの参照先", "期待する出力・副作用"),
    "基本設計の契約 ID・項目名": ("前提・データ・呼び出し条件", "試験手順・コードの参照先", "期待する応答・状態変化"),
    "要件定義の条件 ID・項目名": ("前提・試験データ", "手順・コードの参照先", "期待結果・合格基準"),
}
RUN_IDENTITY = ("実行 ID", CASE, "実施日時", "対象版・環境")
RUN_OBSERVATIONS = ("実際の操作", "実際の結果", "判定", "ログ・証跡の参照先", "原因・修正・再判定（該当時）")
RUN_COLUMNS = (*RUN_IDENTITY, "対応仕様・対象・照合根拠", *TEST_CONTENT, *RUN_OBSERVATIONS)
LEGACY_RUN_COLUMNS = (*RUN_IDENTITY, "試行時の入力・手順・期待結果", *RUN_OBSERVATIONS)
REQUIREMENT_SECTION = "要件との対応（必須）"
REQUEST_SOURCES = "要求の情報源（必須）"
ADOPTED_REQUIREMENTS = "要件一覧（必須）"
REQUIREMENTS_OVERVIEW = "概要（必須）"
REQUIREMENTS_STRUCTURE = "全体構成（必須）"
FUNCTIONAL_REQUIREMENTS = "機能要件（必須）"
NONFUNCTIONAL_REQUIREMENTS = "非機能要件（補足）"
ACCEPTANCE_SECTION = "受け入れ条件（本番必須）"
REQUIREMENT_SECTIONS = (FUNCTIONAL_REQUIREMENTS, NONFUNCTIONAL_REQUIREMENTS)
NONFUNCTIONAL_VIEWPOINTS = (
    "可用性", "性能・拡張性", "運用・保守性", "移行性", "セキュリティ", "システム環境・エコロジー",
)
NONFUNCTIONAL_REQUIREMENT_COLUMNS = ["要件ID", "観点", "要件", "要件内容", "根拠・関連ID", "受入条件", "備考"]
REQUIREMENT_ACCEPTANCE_COLUMNS = ["受入条件ID", "項目名", "前提", "手順", "合格基準", "対応ID", "備考"]
PREVIOUS_REQUIREMENT_ACCEPTANCE_COLUMNS = ["受入条件ID", "項目名", "対応要件ID", "前提", "手順", "合格基準", "備考"]
COMPACT_REQUIREMENT_COLUMNS = [
    "要件 ID・項目名", "適用条件", "達成する振る舞い・品質", "採用理由・要求元", "判定条件の参照先",
]
LEGACY_ACCEPTANCE_COLUMNS = ["条件 ID・項目名", "要件 ID・項目名", "前提", "操作・入力", "期待結果・合格基準"]
SPLIT_REQUIREMENT_COLUMNS = ["要件 ID", "項目名", *COMPACT_REQUIREMENT_COLUMNS[1:]]
SPLIT_ACCEPTANCE_COLUMNS = ["条件 ID", "項目名", "対応要件 ID", *LEGACY_ACCEPTANCE_COLUMNS[2:]]
COMPACT_REVISION_COLUMNS = ["版", "日付", "担当", "変更箇所", "変更内容"]
LEGACY_USE_CASE_HEADERS = ("ユースケース・要件 ID", "アクター・開始条件", "前提・基本フロー",
                           "代替・例外フロー", "事後条件", "ユースケース図・参照先")
SOURCE_TARGETS = "関連する要件 ID・項目名"
PENDING_REQUEST = {"保留", "未確定", "確認待ち"}
ISSUE_REFERENCE = re.compile(r"(?<![A-Za-z0-9_.-])Q-[0-9]{3,}(?![A-Za-z0-9_.-])")
INVESTIGATION_OVERVIEW = "調査概要（必須）"
INVESTIGATION_RESULTS = "調査結果（必須）"
INVESTIGATION_COLUMNS = ["項番", "ID", "課題", "課題詳細", "調査結果", "参照先"]
LEGACY_INVESTIGATION_COLUMNS = [*INVESTIGATION_COLUMNS[:-1], "情報源"]
INVESTIGATION_COVER = ("版", "日付", "担当者")
CONTRACT_SECTION = "要素間の契約（補足）"
CONTRACT_COLUMN = "契約 ID・項目名（該当時）"
RELEASE_FIELD = "利用可能な状態かの判定"
RELEASE_CHECKS = "最終確認（必須）"
RELEASE_DECISION = "リリース判定（必須）"
RELEASE_EXCEPTIONS = "最終確認の例外承認（補足）"
RELEASE_GO = {"公開可", "公開可能", "利用可", "利用可能", "配布可", "配布可能", "リリース可", "リリース可能", "可", "go"}
RELEASE_NO_GO = {"公開不可", "利用不可", "配布不可", "リリース不可", "不可", "no-go", "no go"}
CHECK_PASSED = RELEASE_GO | {"合格", "成功", "適合", "ok", "pass", "passed"}
FAILED_CHECK_VERDICTS = {"不合格", "失敗", "不適合", "ng", "fail", "failed"}
CHECK_FAILED = RELEASE_NO_GO | FAILED_CHECK_VERDICTS
EXCEPTION_FIELDS = ("残存リスク・適用条件", "受容理由", "承認者")
@dataclass
class DocumentInspection:
    sections: dict[str, list[SyntaxTreeNode]]
    section_count: int
    messages: list[str]
    blocking: list[str]
    design_evidence: dict[Path, str]


def node_text(node: SyntaxTreeNode) -> str:
    if node.type == "inline" or not node.children:
        return node.content.strip()
    return " ".join(map(node_text, node.children)).strip()


def markdown_table_cells(line: str) -> list[str]:
    """Read source cells, including cells beyond the header and escaped pipes."""
    cells = escapedSplit(line.strip())
    if cells and cells[0] == "":
        cells = cells[1:]
    if cells and cells[-1] == "":
        cells.pop()
    return [cell.strip() for cell in cells]


def read_sections(path: Path, *, duplicate_errors: list[str] | None = None) -> dict[str, list[SyntaxTreeNode]]:
    source = path.read_text(encoding="utf-8-sig")
    lines = source.split("\n")
    tree = SyntaxTreeNode(MARKDOWN.parse(source))
    sections: dict[str, list[SyntaxTreeNode]] = {}
    current = None
    for node in tree.children:
        if node.type == "heading" and node.tag == "h2":
            title = node_text(node)
            if title in sections:
                message = f"見出しが重複している。{title}"
                if duplicate_errors is None:
                    raise ValueError(message)
                duplicate_errors.append(message)
            current = sections.setdefault(title, [])
        elif current is not None:
            if node.type == "table" and title in {
                RELEASE_CHECKS, RELEASE_DECISION, RELEASE_EXCEPTIONS, CASE_SECTION, RUN_SECTION,
                REQUEST_SOURCES, ADOPTED_REQUIREMENTS, INVESTIGATION_RESULTS, ACCEPTANCE_SECTION,
                *REQUIREMENT_SECTIONS,
            }:
                # The parser pads short rows and drops extra cells, hiding shifted values.
                start, end = node.map
                node.meta["source_rows"] = [markdown_table_cells(line) for line in lines[start + 2:end]]
            current.append(node)
    return sections


def current_requirement_table(rows: list[list[str]]) -> list[list[str]]:
    """Accept the previous split-table layout without changing its associations."""
    columns, *data = rows
    if columns == PREVIOUS_REQUIREMENT_ACCEPTANCE_COLUMNS:
        return [REQUIREMENT_ACCEPTANCE_COLUMNS, *[
            [*row[:2], *row[3:6], row[2], row[6]] if len(row) == len(columns) else row for row in data
        ]]
    if columns == [*REQUIREMENT_ACCEPTANCE_COLUMNS[:5], "対応要件ID", "備考"]:
        return [REQUIREMENT_ACCEPTANCE_COLUMNS, *data]
    if (len(columns) == 7 and columns[:2] in (["要件ID", "機能"], ["要件ID", "観点"])
            and columns[4] in {"根拠・関連要求ID", "根拠・要求ID"}):
        return [[*columns[:4], "根拠・関連ID", *columns[5:]], *data]
    return rows


def table_rows(table: SyntaxTreeNode, *, split_ids: bool = False) -> list[list[str]]:
    rows = [
        [node_text(cell) for cell in row.children]
        for group in table.children
        for row in group.children
    ]
    columns, data = rows[0], table.meta.get("source_rows", rows[1:])
    # Existing test and requirement matching uses the stable combined key.
    if not split_ids and columns in (SPLIT_REQUIREMENT_COLUMNS, SPLIT_ACCEPTANCE_COLUMNS):
        headers = COMPACT_REQUIREMENT_COLUMNS if columns == SPLIT_REQUIREMENT_COLUMNS else LEGACY_ACCEPTANCE_COLUMNS
        return [headers, *[[" ".join(filter(None, row[:2])), *row[2:]] if len(row) >= 2 else row for row in data]]
    columns, *data = current_requirement_table([columns, *data])
    if not split_ids and columns == REQUIREMENT_ACCEPTANCE_COLUMNS:
        return [[*LEGACY_ACCEPTANCE_COLUMNS, "備考"], *[
            [" ".join(filter(None, row[:2])), row[5], *row[2:5], row[6]] if len(row) == len(columns) else row
            for row in data
        ]]
    return [columns, *data]


def section_rows(
    sections: dict[str, list[SyntaxTreeNode]], title: str, *, all_tables: bool = False
) -> list[dict[str, str]]:
    if title == ADOPTED_REQUIREMENTS and title not in sections and any(name in sections for name in REQUIREMENT_SECTIONS):
        return [
            {**row, "要件 ID・項目名": f"{row.get('要件ID', '')} {row.get('要件', '')}".strip()}
            for name in REQUIREMENT_SECTIONS for row in section_rows(sections, name)
        ]
    records = []
    for node in sections.get(title, []):
        if node.type == "table":
            headers, *rows = table_rows(node)
            records.extend(dict(zip(headers, row)) for row in rows if any(row))
            if not all_tables:
                break
    return records


def item_id(value: str) -> str:
    return re.split(r"[\s:：]+", value.replace("`", "").strip(), maxsplit=1)[0]


def visible_text(value: str, *, mask_code: bool = False) -> str:
    """Read inline Markdown labels and code, preserving case and visible line breaks."""
    html = InlineHTMLText()
    for token in MARKDOWN.parseInline(value)[0].children or []:
        if token.type == "html_inline":
            html.feed(token.content)
        elif not html.hidden and token.type in {"text", "code_inline"}:
            html.parts.append("…" if mask_code and token.type == "code_inline" else token.content)
        elif not html.hidden and token.type in {"hardbreak", "softbreak"}:
            html.parts.append("\n")
    return "".join(html.parts)


def trial_list_error(header: str, value: str) -> str | None:
    """Check each visible line. A number inside a literal input is not another operation."""
    lines = visible_text(value).split("\n")
    layout = visible_text(value, mask_code=True).split("\n") if "`" in value else lines
    ordered = header == "手順"
    for number, (line, structure) in enumerate(zip(lines, layout), 1):
        marker = rf"{number}\.[ \t]+" if ordered else r"(?:[-*+][ \t]+|[・•][ \t]*)"
        match = re.match(marker, structure.strip())
        if not match:
            if ordered:
                return f"手順の{number}行目を「{number}. 操作」で記録する"
            return f"{number}行目を箇条書きで記録する"
        item = line.strip()[match.end():]
        extra_marker = r"(?<!\S)[0-9]+\.[ \t]+\S" if ordered else r"(?<!\S)[-+*•][ \t]+\S"
        if re.search(extra_marker, structure.strip()[match.end():]):
            return "各項目を <br> で改行し、1行に1件を記録する"
        error = cell_error(item, required=True)
        if error:
            return f"{number}行目 — {error}"
    return None


def legacy_test_headers(headers: list[str]) -> tuple[str, ...]:
    if tuple(headers) == RUN_COLUMNS:
        return LEGACY_RUN_COLUMNS
    if headers[:2] == ["不具合 ID", "ケース・発見 RUN"]:
        return ("ケース・実行 ID", "期待結果との差異", "影響・再現条件", "処置・再試験方針", "課題 ID・証跡（該当時）")
    if len(headers) == 6 and headers[0] == CASE and tuple(headers[3:]) == TEST_CONTENT:
        legacy = LEGACY_CASE_CONTENT.get(headers[1])
        if legacy:
            return (*headers[:3], *legacy)
    return ()


def issue_references(phase: str, documents: list[dict[str, list[SyntaxTreeNode]]]) -> set[str]:
    """Read explicit handoffs only in the phase's unresolved-items table."""
    fields = {
        "investigation": ("未確認事項（補足）", "次の確認・課題 ID（該当時）"),
        "requirements-definition": ("未確定事項と依存関係（補足）", "課題 ID・参照先"),
    }
    if phase not in fields:
        return set()
    section, column = fields[phase]
    tickets = set()
    for document in documents:
        if phase == "investigation" and INVESTIGATION_RESULTS in document:
            for row in section_rows(document, INVESTIGATION_RESULTS):
                tickets.update(ISSUE_REFERENCE.findall(visible_text(row.get("ID", ""))))
            continue
        for row in section_rows(document, section, all_tables=True):
            label = visible_text(row.get(column, ""))
            tickets.update(ISSUE_REFERENCE.findall(label))
        if phase == "requirements-definition" and any(name in document for name in REQUIREMENT_SECTIONS):
            for name in (*REQUIREMENT_SECTIONS, ACCEPTANCE_SECTION):
                for row in section_rows(document, name):
                    tickets.update(ISSUE_REFERENCE.findall(visible_text(row.get("備考", ""))))
            for _, _, status, decision in original_requests(document):
                if status in PENDING_REQUEST:
                    tickets.update(ISSUE_REFERENCE.findall(decision))
    return tickets


def release_text(value: str) -> str:
    return visible_text(value).strip().rstrip("。").casefold()


def release_verdict(value: str, positive: set[str], negative: set[str]) -> str:
    # Only a whole affirmative verdict authorizes release. Preserve explicit denials
    # in conflicting records (e.g. 公開可／公開不可) and in verdicts followed by a reason.
    if value in positive:
        return "公開可"
    terms = (part.strip() for part in re.split(r"[（()）/／、,，:：;；。→\n]+", value))
    if not negative.isdisjoint(terms):
        return "公開不可"
    return "保留"


def concrete_release_field(value: str) -> bool:
    text = release_text(value)
    label = re.split(r"[（(]", text, maxsplit=1)[0].strip()
    undecided = re.fullmatch(r"(?:(?:承認者|担当者|責任者)[\s:：は]*)?(?:未定|不明|未指定|未承認|承認待ち|未確定|確認待ち)", label)
    return (
        any(character.isalnum() for character in text) and not cell_error(text, required=True)
        and label not in PLACEHOLDERS | {"なし", "無し", "承認者", "担当者", "pending", "unknown"}
        and not undecided
    )


def accepted_release_exceptions(sections: dict[str, list[SyntaxTreeNode]]) -> set[str]:
    nodes = sections.get(RELEASE_EXCEPTIONS, [])
    tables = [table_rows(node) for node in nodes if node.type == "table"]
    if len(tables) != 1 or tables[0][0] != ["確認項目", *EXCEPTION_FIELDS]:
        return set()
    notes = (release_text(node_text(node)) for node in nodes if node.type in {"paragraph", "blockquote"})
    if any(note in STATUS_LABELS or recorded_status(note) for note in notes):
        return set()
    approvals = tables[0][1:]
    counts = Counter(visible_text(row[0]).strip() for row in approvals if row)
    return {
        item for row in approvals if len(row) == len(EXCEPTION_FIELDS) + 1
        if (item := visible_text(row[0]).strip()) and counts[item] == 1
        and all(concrete_release_field(value) for value in row)
    }


def release_publication(sections: dict[str, list[SyntaxTreeNode]]) -> tuple[str, list[str]]:
    """Return the release document's effective publication decision and its blockers."""
    values = []
    pending = []
    for title in (RELEASE_DECISION, RELEASE_CHECKS):
        for node in sections.get(title, []):
            if node.type != "table":
                continue
            headers, *rows = table_rows(node)
            decision_table = title == RELEASE_DECISION and headers == ["記録項目", "内容"]
            for row in rows:
                if len(row) != len(headers):
                    pending.append(f"{title} — {row[0] if row else '空行'}の列数を確認する")
                if decision_table and row and visible_text(row[0]).strip() == RELEASE_FIELD:
                    # A misplaced denial in this decision row still rules out publication.
                    values.extend(release_text(cell) for cell in row[1:])
    verdicts = [release_verdict(value, RELEASE_GO, RELEASE_NO_GO) for value in values]
    if "公開不可" in verdicts:
        return "公開不可", [f"{RELEASE_DECISION} — {RELEASE_FIELD}に公開不可の決定がある"]
    if verdicts != ["公開可"]:
        return "保留", [f"{RELEASE_DECISION} — {RELEASE_FIELD}が保留・未確定。公開可否を一つ記録する"]

    checks = section_rows(sections, RELEASE_CHECKS, all_tables=True)
    if not checks:
        return "保留", [f"{RELEASE_CHECKS} — 確認項目と判定の記録がない"]
    item_counts = Counter(visible_text(row.get("確認項目", "")).strip() for row in checks)
    accepted = accepted_release_exceptions(sections) if values == ["公開可"] else set()
    denied = []
    for check in checks:
        item = visible_text(check.get("確認項目", "")).strip()
        value = release_text(check.get("判定", ""))
        verdict = release_verdict(value, CHECK_PASSED, CHECK_FAILED)
        prefix = f"{RELEASE_CHECKS} — {item or '確認項目未記入'}"
        missing = [
            field for field in ("確認項目", "対象版・環境", "確認方法・条件", "実際の結果", "証跡の参照先")
            if not concrete_release_field(check.get(field, ""))
        ]
        if missing:
            pending.append(f"{prefix}の記録が不足（{'、'.join(missing)}）")
        if verdict == "公開不可":
            if item in accepted and item_counts[item] == 1 and value in FAILED_CHECK_VERDICTS:
                continue
            denied.append(f"{prefix}の判定は{check['判定']}。項目別の例外承認と明示的な公開可の決定を確認する")
        elif verdict == "保留":
            pending.append(f"{prefix}の判定が未確定（{check.get('判定') or '未記入'}）")
    if denied:
        return "公開不可", denied + pending
    if pending:
        return "保留", pending
    return "公開可", []


def recorded_rows(
    rows: list[list[str]], fixed_labels: set[str]
) -> list[list[str]]:
    return [
        row for row in rows
        if row and (any(row[1:]) or (row[0] and row[0] not in fixed_labels))
    ]


def check_table(
    template: list[list[str]],
    rows: list[list[str]],
    required: bool,
    *,
    required_only: bool = False,
) -> list[str]:
    headers = template[0]
    fixed_labels = [row[0] for row in template[1:] if row[0]]
    if not rows:
        return ["テンプレートの列見出しを使う"]
    if rows[0] != headers:
        legacy = LEGACY_USE_CASE_HEADERS if headers[0] == "利用場面・要件 ID" else legacy_test_headers(headers)
        if not rows[0] or tuple(rows[0]) != legacy:
            return ["テンプレートの列見出しを使う"]
        headers = rows[0]

    data = rows[1:]
    if SOURCE_TARGETS in headers or "採用理由・要求元" in headers:
        data = [[visible_text(value).strip() for value in row] for row in data]
    if RELEASE_FIELD in fixed_labels:
        data = [[visible_text(row[0]).strip(), *row[1:]] if row else [] for row in data]
    reason_column = headers.index("理由") if "理由" in headers else None
    content_fields = TEST_CONTENT if CASE in headers and all(name in headers for name in TEST_CONTENT) else ()
    errors = []
    if fixed_labels:
        labels = [row[0] for row in data if any(row)]
        errors.extend(
            f"記録項目がない。{label}" for label in fixed_labels
            if label not in labels and not (required_only and label.endswith("（該当時）"))
        )
        if len(labels) != len(set(labels)):
            errors.append("記録項目の行が重複している")
    if not any(any(row) for row in data):
        return [*errors, "記録行が空欄"]

    for number, row in enumerate(data, 1):
        if len(row) != len(headers):
            errors.append(f"記録行 {number} の列数は{len(row)}。テンプレートの{len(headers)}列で記録する")
            continue
        if not any(row):
            continue
        label = row[0] or f"記録行 {number}"
        for index, (header, value) in enumerate(zip(headers, row)):
            if index == 0 and label in fixed_labels:
                continue
            if headers == ["確認項目", *EXCEPTION_FIELDS] and not concrete_release_field(value):
                errors.append(f"{label}／{header} — 例外承認の具体的な内容を記録する")
                continue
            conditional = header.endswith("（該当時）")
            if fixed_labels and index > 0:
                conditional = conditional or label.endswith("（該当時）")
            if required_only and conditional:
                continue
            # An individual request can have an agreed exclusion or a tracked decision.
            if header == SOURCE_TARGETS and recorded_status(value) in PENDING_REQUEST | {"対象外"}:
                continue
            if (not value and header in {"図の参照先（該当時）", "DB設計付表（該当時）"} and "適用判断" in headers
                    and row[headers.index("適用判断")] == "不要"):
                continue
            verdict_column = (headers[0] == "実行 ID" and header == "判定") or (
                "初回判定" in headers and header in {"初回判定", "最終判定"}
            )
            if verdict_column and value in TEST_OUTCOMES:
                continue
            if label == RELEASE_FIELD and header == "内容" and (
                release_text(value) == "保留" or recorded_status(release_text(value)) == "保留"
            ):
                # A documented hold is a release decision. Publication is checked separately.
                continue
            if header == "判定" and value in STATUS_LABELS and "未確認の理由・影響（該当時）" in headers:
                reason = row[headers.index("未確認の理由・影響（該当時）")]
                if not cell_error(release_text(reason), required=True):
                    continue
            # The review-specific check reports pending decisions with the affected screen.
            if header == "判断" and "試作の版・参照先" in headers and value in {"確認待ち", "再確認待ち", "保留"}:
                continue
            if header == "状況" and value in STATUS_LABELS and reason_column is not None:
                value = f"{value}（{row[reason_column]}）"
            mandatory = required and not conditional
            error = trial_list_error(header, value) if header in content_fields else cell_error(value, mandatory)
            if mandatory and not error:
                actual = visible_text(value).strip()
                status_column = (fixed_labels and index > 0 and label.endswith(("状況", "状態"))) or header.endswith(("状況", "状態", "判定"))
                if DEFERRED_VALUE.fullmatch(actual) or (not status_column and actual.rstrip("。") in {"確認済み", "反映済み", "対応済み"}):
                    error = "工程完了に必要な内容がない。決定値・具体的な結果を原資料と照合して記入する"
            if error:
                errors.append(f"{label}／{header} — {error}")
    return errors


def check_section(
    expected: list[list[str]],
    nodes: list[SyntaxTreeNode],
    label: str,
    mode: str | None,
    *,
    required_only: bool = False,
    split_ids: bool = False,
) -> list[str]:
    tables = [table_rows(node, split_ids=split_ids) for node in nodes if node.type == "table"]
    fixed = {row[0] for row in expected[1:] if row[0]}
    has_data = any(recorded_rows(table[1:], fixed) for table in tables)
    statuses = [
        status for node in nodes
        if node.type in {"paragraph", "blockquote"}
        if (status := recorded_status(node_text(node)))
    ]

    required_mode = MODE_LABELS.get(label)
    if required_mode and required_mode != mode:
        if "対象外" in statuses and not has_data:
            return []
        return ["対象外の開発区分。見出しを残し、対象外（理由）を記録する"]

    required = label != "補足"
    if statuses and has_data:
        return ["章の適用結果と記入済みの行を確認する。適用結果が行ごとに異なる場合は各欄に記録する"]
    if statuses and not has_data:
        if required:
            return ["必須項目の具体的な内容を記録する"]
        return []
    if not has_data or len(tables) != 1:
        return ["記録欄を記入する" if required else "記録欄または適用結果と理由を記入する"]
    return check_table(expected, tables[0], required, required_only=required_only)


def check_basic_design_contracts(sections: dict[str, list[SyntaxTreeNode]]) -> list[str]:
    requirements = next(
        (table_rows(node) for node in sections.get(REQUIREMENT_SECTION, []) if node.type == "table"),
        [],
    )
    if not requirements or CONTRACT_COLUMN not in requirements[0]:
        return []

    errors = []
    referenced = set()
    column = requirements[0].index(CONTRACT_COLUMN)
    for row in requirements[1:]:
        value = row[column]
        status = recorded_status(value)
        if status in {"該当なし", "対象外"}:
            continue
        if status:
            errors.append(f"{REQUIREMENT_SECTION} — {row[0]} の契約の適用が未確定")
        elif not cell_error(value, required=True):
            referenced.add(value.strip("`").strip())

    contracts = next(
        (table_rows(node) for node in sections.get(CONTRACT_SECTION, []) if node.type == "table"),
        [],
    )
    recorded = set()
    if contracts and "確定状況" in contracts[0]:
        for row in contracts[1:]:
            if not any(row):
                continue
            key = row[0].strip("`").strip()
            recorded.add(key)
            for header, value in zip(contracts[0], row):
                if header == "確定状況":
                    error = None if value.strip("`") == "確定" else "契約を確定してから完了を判断する"
                else:
                    error = cell_error(value, required=True)
                if error:
                    errors.append(f"{CONTRACT_SECTION} — {key}／{header} — {error}")
    for key in sorted(referenced - recorded):
        errors.append(f"{CONTRACT_SECTION} — 要件との対応にある契約 {key} の記録がない")
    return errors


def document_templates() -> dict[str, Path]:
    return {
        path.parent.parent.name: path for path in PHASE_DIR.glob("*/references/template.md")
    }


def original_requests(sections: dict[str, list[SyntaxTreeNode]]) -> Iterator[tuple[str, str, str | None, str]]:
    for row in section_rows(sections, REQUEST_SOURCES):
        source = visible_text(row.get("要求元・資料", "")).strip()
        location = visible_text(row.get("対象の版・参照先", "")).strip()
        target = visible_text(row.get(SOURCE_TARGETS, "")).strip()
        decision = visible_text(row.get("確認事項・課題 ID（該当時）", "")).strip()
        yield f"{REQUEST_SOURCES} — {source}／{location}", target, recorded_status(target), decision


def check_requirement_decisions(
    sections: dict[str, list[SyntaxTreeNode]], ledger: dict[str, dict]
) -> tuple[set[str], list[str]]:
    exclusions = set()
    errors = []
    decided = {"対応待ち", "完了"}
    for source, _, status, decision in original_requests(sections):
        tickets = set(ISSUE_REFERENCE.findall(decision))
        if not tickets:
            continue
        if status in PENDING_REQUEST and all(ledger.get(key, {}).get("状態") in decided for key in tickets):
            errors.append(f"{source} — {'、'.join(sorted(tickets))} は決定済み。採否を要件または対象外の記録に反映する")
        if status != "対象外":
            continue
        # A cited original or meeting record can establish agreement independently of the ledger.
        other_reference = re.sub(
            r"課題(?:管理表|台帳|\s*ID)?|の?(?:決定|回答|合意)(?:記録|内容|履歴)?|を?参照(?:先)?",
            "", ISSUE_REFERENCE.sub("", decision),
        )
        if any(character.isalnum() for character in other_reference):
            continue
        exclusions.update(tickets)
        for key in sorted(tickets):
            row = ledger.get(key, {})
            fields = ["回答・決定内容", "判断根拠・参照先"]
            if row.get("判断区分") == "顧客判断":
                fields.append("確認先")
            try:
                iso_date(row.get("回答・決定日", ""))
                if row.get("状態") in decided and all(concrete_release_field(row.get(field, "")) for field in fields):
                    continue
            except ValueError:
                pass
            errors.append(f"{source} — 対象外の根拠 {key} の決定・回答元・日付・根拠を課題管理表で確認する")
    return exclusions, errors


def source_requirement_targets(target: str, aliases: dict[str, set[str]], declared: set[str]) -> Iterator[str]:
    # Resolve exact names before splitting because names can contain punctuation and spaces.
    references = [target]
    for separator in (r"\n", r"[、,，;；]", r"[・/／]"):
        references = [
            piece.strip() for reference in references
            for piece in ([reference] if reference in aliases else re.split(separator, reference))
        ]
    for reference in filter(None, references):
        caption = re.match(r"([A-Za-z][A-Za-z0-9_.-]*)[\s:：]+(.+)", reference)
        if reference in aliases or not caption or caption[1] not in declared:
            yield reference
            continue
        # A legacy "ID description" still identifies the item when its caption changed.
        yield caption[1]
        for token in re.findall(r"[A-Za-z][A-Za-z0-9_.-]*", caption[2]):
            if token in declared or re.fullmatch(r"[A-Z][A-Za-z0-9_.-]*[0-9][A-Za-z0-9_.-]*", token):
                yield token


def check_requirement_sources(sections: dict[str, list[SyntaxTreeNode]]) -> list[str]:
    """Trace declared original items in both directions; reviewers compare their actual meaning."""
    errors = []
    declared = set()
    aliases: dict[str, set[str]] = defaultdict(set)
    for row in section_rows(sections, ADOPTED_REQUIREMENTS):
        label = visible_text(row.get("要件 ID・項目名", "")).strip()
        if not label:
            continue
        # A named item may contain spaces. Shorten ID-prefixed labels, e.g. "R-12 予約取消".
        key = label
        names = {label}
        parts = re.split(r"[\s:：]+", label, maxsplit=1)
        if len(parts) == 2 and re.fullmatch(r"[A-Za-z0-9_.-]+", parts[0]):
            identifier, title = parts
            if re.search(r"[0-9_.-]", identifier) or label[len(identifier):].lstrip().startswith((":", "：")):
                key = identifier
                names.update((key, title))
            elif identifier.isupper():
                # "API 取消受付" and "API 取消通知" can be distinct item names.
                names.add(identifier)
        if key in declared:
            errors.append(f"{ADOPTED_REQUIREMENTS} — 要件 ID・項目名 {key} が重複している")
        declared.add(key)
        for name in names:
            aliases[name].add(key)

    linked = set()
    handoffs = issue_references("requirements-definition", [sections])
    for prefix, target, status, decision in original_requests(sections):
        if status == "対象外":
            if not concrete_release_field(decision) or decision in {"未合意", "合意待ち"}:
                errors.append(f"{prefix} — 対象外の合意を確認できる決定・原資料の参照先を記録する")
            continue
        if status in PENDING_REQUEST:
            tickets = set(ISSUE_REFERENCE.findall(decision))
            if not tickets or tickets - handoffs:
                missing = "、".join(sorted(tickets - handoffs)) or "課題 ID"
                errors.append(f"{prefix} — {missing} を確認事項欄と「未確定事項と依存関係」の課題欄に対応付ける")
            continue
        references = list(source_requirement_targets(target, aliases, declared))
        if target and not references:
            errors.append(f"{prefix} — 対応する要件 ID・項目名を記録する")
        for reference in references:
            matches = aliases.get(reference, set())
            if len(matches) == 1:
                linked.update(matches)
            else:
                errors.append(f"{prefix} — 要件一覧で「{reference}」に対応する要件を一意に特定できない")

    for key in sorted(declared - linked):
        errors.append(f"{ADOPTED_REQUIREMENTS} — {key} に対応する原要求・制約が「要求の情報源」にない")
    return errors


def check_screen_review(
    expected: list[list[str]], sections: dict[str, list[SyntaxTreeNode]], mode: str | None
) -> list[str]:
    sources = section_rows(sections, REQUEST_SOURCES)
    declared = any(item_id(row.get("要求元・資料", "")) == "画面試作" for row in sources)
    if SCREEN_REVIEW not in sections:
        # Existing requirements documents without a screen prototype keep their original format.
        return ["要求の情報源にある画面試作のレビュー記録がない"] if declared else []

    nodes = sections[SCREEN_REVIEW]
    reviews = section_rows(sections, SCREEN_REVIEW)
    excluded = any(
        recorded_status(node_text(node)) in {"該当なし", "対象外"}
        for node in nodes if node.type in {"paragraph", "blockquote"}
    )
    if excluded and not reviews:
        return ["要求の情報源の画面試作を対象外にできない"] if declared else []

    errors = [
        f"{row.get('画面・操作', '')} — 利用者確認と採否が未確定（{row['判断']}）"
        for row in reviews if "判断" in row and row["判断"] not in {"採用", "変更なし", "見送り"}
    ]
    structure_errors = check_section(expected, nodes, "必須", mode, required_only=True)
    if structure_errors:
        return errors + structure_errors
    if not declared:
        errors.append("提示した版を「要求の情報源」に「画面試作」として記録する")
    requirements = {item_id(row.get("要件 ID・項目名", "")) for row in section_rows(sections, ADOPTED_REQUIREMENTS)}
    condition_section, target = "受け入れ条件（本番必須）", "要件 ID・項目名"
    if mode == "poc":
        condition_section, target = "仮説と成功条件（試作必須）", "要件・確認対象"
    condition_pairs = {
        (item_id(row.get(target, "")), item_id(row.get("条件 ID・項目名", "")))
        for row in section_rows(sections, condition_section)
    }
    for row in reviews:
        if row["判断"] == "採用":
            requirement = item_id(row["要件 ID・項目名（該当時）"])
            condition = item_id(row["条件 ID・項目名（該当時）"])
            if requirement not in requirements or (requirement, condition) not in condition_pairs:
                errors.append(f"{row['画面・操作']} — 採用した要件 {requirement} と判定条件 {condition} の対応を確認する")
    return errors


def check_design_artifacts(phase: str, source: Path, sections) -> tuple[list[str], dict[Path, str]]:
    problems: list[str] = []
    files: dict[Path, str] = {}

    def figure(owner, value, kind):
        try:
            for ref in design.destinations(value):
                if not ref:
                    raise ValueError(f"{kind}が必要。図の参照先を記録する。")
                asset = design.read_figure(owner, ref, kind)
                files[asset.path] = asset.digest
        except (OSError, ValueError) as exc:
            problems.append(str(exc))

    def applies(row):
        decision = visible_text(row.get("適用判断", "")).strip()
        if decision not in {"必要", "不要"}:
            problems.append("設計図・DB設計の適用判断には「必要」または「不要」と理由を記録する")
        return decision == "必要"

    if phase == "basic-design":
        for row in section_rows(sections, design.BASIC):
            if applies(row):
                figure(source, row.get("図の参照先（該当時）", ""), row.get("図の種類", ""))
    if phase != "detailed-design":
        return problems, files

    specs = {item_id(visible_text(r.get("仕様 ID・項目名", "")))
             for r in section_rows(sections, "部品仕様（必須）")}
    links = set()
    for row in section_rows(sections, design.FUNCTIONS):
        feature = item_id(visible_text(row.get("機能 ID・項目名", "")))
        spec = item_id(visible_text(row.get("部品仕様 ID", "")))
        if spec not in specs or (feature, spec) in links:
            problems.append(f"{feature} — 部品仕様 {spec} の参照または重複を確認する")
        links.add((feature, spec))
        figure(source, row.get("シーケンス図", ""), design.SEQUENCE)
    for missing in sorted(specs - {spec for _, spec in links}):
        problems.append(f"{missing} — 機能別の実装仕様とシーケンス図がない")
    scope = next((r.get("内容", "") for r in section_rows(sections, "設計対象と参照資料（必須）")
                  if r.get("記録項目") == "対象機能 ID"), "")
    declared = {token for token in re.split(r"[\s,、，]+", visible_text(scope).strip()) if token}
    mapped = {feature for feature, _ in links}
    for missing in sorted(declared - mapped):
        problems.append(f"対象機能 {missing} の実装仕様・シーケンス図がない")
    for extra in sorted(mapped - declared):
        problems.append(f"機能 {extra} が対象機能 ID に含まれていない")

    rows = section_rows(sections, design.DATABASE)
    if len(rows) != 1:
        problems.append("DB設計の適用判断を1行で記録する")
    elif applies(rows[0]):
        try:
            appendix = design.annex_from_row(source, rows[0])
            files[appendix] = digest(appendix)
            annex = read_sections(appendix)
            for title, nodes in read_sections(design.DB_TEMPLATE).items():
                template = next(table_rows(n) for n in nodes if n.type == "table")
                if title not in annex:
                    problems.append(f"DB設計付表／{title} がない")
                else:
                    problems.extend(f"DB設計付表／{title} — {error}"
                                    for error in check_section(template, annex[title], "必須", None))
            for row in section_rows(annex, "データモデル（必須）"):
                figure(appendix, row.get("データモデル図", ""), "データモデル図")
            feature_ids = {feature for feature, _ in links}
            for title in ("アクセスと索引（必須）", "更新・排他（必須）"):
                for row in section_rows(annex, title):
                    feature = item_id(visible_text(row.get("機能 ID", "")))
                    if feature not in feature_ids:
                        problems.append(f"DB設計付表／{title} — 機能別の実装仕様に {feature} がない")
        except (OSError, ValueError) as exc:
            problems.append(f"DB設計付表 — {exc}")
    return problems, files


def inspect_compact_investigation(sections: dict[str, list[SyntaxTreeNode]]) -> DocumentInspection:
    errors = []
    metadata = {row.get("記録項目"): row.get("内容", "")
                for row in section_rows(sections, "文書管理（必須）")}
    for label in INVESTIGATION_COVER:
        if error := cell_error(metadata.get(label, ""), required=True):
            errors.append(f"文書管理 — {label}：{error}")
    if metadata.get("日付"):
        try:
            iso_date(metadata["日付"])
        except ValueError:
            errors.append("文書管理 — 日付を YYYY/MM/DD で記録する")
    purpose = sections.get(INVESTIGATION_OVERVIEW, [])
    has_purpose = any(node.type == "paragraph" and node_text(node).strip() for node in purpose)
    if not has_purpose:
        has_purpose = any(
            recorded_subheadings(nodes) & {"調査目的", "背景と目的"}
            for title, nodes in sections.items() if title == INVESTIGATION_RESULTS or title.isdecimal()
        )
    if not has_purpose:
        errors.append("調査目的 — 目的と対象範囲を文章で記録する")
    tables = [node for node in sections[INVESTIGATION_RESULTS] if node.type == "table"]
    if len(tables) != 1:
        errors.append("調査結果 — 結果と根拠を1つの表に記録する")
    else:
        headers, *rows = table_rows(tables[0])
        if headers not in (INVESTIGATION_COLUMNS, LEGACY_INVESTIGATION_COLUMNS) or not rows:
            errors.append("調査結果 — 6列の見出しと結果を記録する")
        else:
            numbers = set()
            ids = set()
            for index, row in enumerate(rows, 1):
                if len(row) != len(headers):
                    errors.append(f"調査結果 — {index}行目の列数を確認する")
                    continue
                number, item = row[:2]
                if not re.fullmatch(r"[0-9]+", number) or int(number) in numbers:
                    errors.append(f"調査結果 — {index}行目の項番を確認する")
                else:
                    numbers.add(int(number))
                if item in ids:
                    errors.append(f"調査結果 — IDが重複している。{item}")
                ids.add(item)
                for label, value in zip(headers[1:], row[1:]):
                    deferred_question = label == "調査結果" and ISSUE_REFERENCE.fullmatch(item) is not None
                    if error := cell_error(visible_text(value), required=not deferred_question):
                        errors.append(f"調査結果 — {index}行目 {label}：{error}")
    return DocumentInspection(sections, 3, errors, errors.copy(), {})


def recorded_subheadings(nodes: list[SyntaxTreeNode]) -> set[str]:
    completed = set()
    heading = ""
    for node in nodes:
        if node.type == "heading":
            heading = node_text(node)
        elif heading and node.type in {"paragraph", "bullet_list"}:
            if not cell_error(visible_text(node_text(node)), required=True):
                completed.add(heading)
    return completed


def check_requirements_scope(nodes: list[SyntaxTreeNode]) -> list[str]:
    required = {"利用者", "対象範囲", "対象外と検証環境"}
    separate_purposes = {"プロジェクトの背景と目的", "今回の要件の背景と目的"}
    headings = {node_text(node) for node in nodes if node.type == "heading"}
    required |= separate_purposes if separate_purposes & headings else {"背景と目的"}
    return [f"「{label}」の内容を記録する" for label in sorted(required - recorded_subheadings(nodes))]


def check_requirement_ids(sections, mode) -> list[str]:
    errors = []
    functions = {visible_text(row.get("機能", "")).strip() for row in section_rows(sections, REQUIREMENTS_STRUCTURE)}
    requirements = set()
    for section, prefix in zip(REQUIREMENT_SECTIONS, ("FR", "NFR")):
        for row in section_rows(sections, section):
            key = visible_text(row.get("要件ID", "")).strip()
            if not re.fullmatch(rf"{prefix}-[0-9]{{2,}}", key):
                errors.append(f"{section} — {key} の要件IDは {prefix}-01 形式で記録する")
            requirements.add(key)
            if section == FUNCTIONAL_REQUIREMENTS and visible_text(row.get("機能", "")).strip() not in functions:
                errors.append(f"{section} — {key} の機能名を「全体構成」と一致させる")
            if section == NONFUNCTIONAL_REQUIREMENTS and visible_text(row.get("観点", "")).strip() not in NONFUNCTIONAL_VIEWPOINTS:
                errors.append(f"{section} — {key} の観点をテンプレートの6分類から選択する")
    source_ids = set()
    for row in section_rows(sections, REQUEST_SOURCES):
        key = visible_text(row.get("要求ID", "")).strip()
        if not re.fullmatch(r"REQ-[0-9]{2,}", key) or key in source_ids:
            errors.append(f"{REQUEST_SOURCES} — {row.get('要求元・資料', '')} の要求IDは REQ-01 形式で一意に記録する")
        source_ids.add(key)
    if mode == "production":
        seen = set()
        for row in section_rows(sections, ACCEPTANCE_SECTION):
            key = item_id(row.get("条件 ID・項目名", ""))
            if not re.fullmatch(r"AC-[0-9]{2,}", key) or key in seen:
                errors.append(f"{ACCEPTANCE_SECTION} — {key} の受入条件IDは AC-01 形式で一意に記録する")
            seen.add(key)
            target = item_id(row.get("要件 ID・項目名", ""))
            if target not in requirements:
                errors.append(f"{ACCEPTANCE_SECTION} — {key} の対応要件ID {target} が要件一覧にない")
    return errors


def inspect_document(phase: str, document: Path, mode: str | None) -> DocumentInspection:
    # The schema for previously authored forms is also the basis for checking their compact equivalents.
    template = "legacy-template.md" if phase in {"investigation", "requirements-definition"} else "template.md"
    # A malformed release record can still contain an explicit NO-GO decision.
    duplicates: list[str] = []
    actual = read_sections(document, duplicate_errors=duplicates if phase == "release" else None)
    structured_requirements = phase == "requirements-definition" and ADOPTED_REQUIREMENTS not in actual and (
        REQUIREMENTS_OVERVIEW in actual or any(name in actual for name in REQUIREMENT_SECTIONS)
    )
    if structured_requirements:
        template = "template.md"
    expected = read_sections(PHASE_DIR / phase / "references" / template)
    if phase == "investigation" and INVESTIGATION_RESULTS in actual:
        return inspect_compact_investigation(actual)
    if phase == "release" and RELEASE_EXCEPTIONS not in actual:
        expected.pop(RELEASE_EXCEPTIONS, None)
    compact_requirements = phase == "requirements-definition" and any(
        node.type == "table" and table_rows(node)[0] == COMPACT_REQUIREMENT_COLUMNS
        for node in actual.get(ADOPTED_REQUIREMENTS, [])
    )
    if not expected:
        raise ValueError("テンプレートの工程見出しがない")
    messages = list(duplicates)
    blocking = list(duplicates)
    for title, nodes in expected.items():
        label = SECTION_LABEL.search(title)
        tables = [node for node in nodes if node.type == "table"]
        if label is None or len(tables) != 1:
            raise ValueError(f"テンプレートの記録区分または表を確認する。{title}")
        if phase == "requirements-definition" and title == SCREEN_REVIEW:
            errors = check_screen_review(table_rows(tables[0]), actual, mode)
            messages.extend(f"{title} — {error}" for error in errors)
            blocking.extend(f"{title} — {error}" for error in errors)
            continue
        category = label[1]
        expected_mode = MODE_LABELS.get(category)
        if expected_mode and mode is None:
            raise ValueError("本番・試作の切り替えがある工程には --mode を指定する")
        required = category != "補足" and (expected_mode is None or mode == expected_mode)
        if title not in actual:
            if (compact_requirements or structured_requirements) and (category == "補足" or expected_mode and not required):
                continue
            message = f"{title} — 見出しと記録がない"
            messages.append(message)
            if required:
                blocking.append(message)
            continue
        rows = table_rows(tables[0], split_ids=structured_requirements)
        if structured_requirements and title == REQUIREMENTS_OVERVIEW:
            missing = {"背景・課題", "目的", "利用者・役割"} - recorded_subheadings(actual[title])
            errors = [f"{title} — 「{name}」の内容を記録する" for name in sorted(missing)]
            messages.extend(errors)
            blocking.extend(errors)
        if compact_requirements:
            if title == ADOPTED_REQUIREMENTS:
                rows = [COMPACT_REQUIREMENT_COLUMNS, *rows[1:]]
            elif title == "文書管理（必須）" and any(
                row.get("記録項目") in INVESTIGATION_COVER for row in section_rows(actual, title)
            ):
                rows = [["記録項目", "内容"], *[[field, ""] for field in INVESTIGATION_COVER]]
            elif title == "目的・利用者・範囲（必須）":
                if not any(node.type == "table" for node in actual[title]):
                    errors = [f"{title} — {message}" for message in check_requirements_scope(actual[title])]
                    messages.extend(errors)
                    blocking.extend(errors)
                    continue
                present = {row.get("記録項目") for row in section_rows(actual, title)}
                rows = [rows[0], *(r for r in rows[1:] if not r[0].endswith("（該当時）") or r[0] in present)]
            elif title == "変更・レビュー履歴（補足）":
                rows = [COMPACT_REVISION_COLUMNS, [""] * len(COMPACT_REVISION_COLUMNS)]
        errors = check_section(rows, actual[title], category, mode, split_ids=structured_requirements)
        messages.extend(f"{title} — {error}" for error in errors)
        if required:
            blocking.extend(
                f"{title} — {error}"
                for error in check_section(rows, actual[title], category, mode, required_only=True,
                                           split_ids=structured_requirements)
            )
    if CASE_SECTION in expected:
        cases = section_rows(actual, CASE_SECTION)
        runs = section_rows(actual, RUN_SECTION)
        if cases and "前提" in cases[0] and runs and tuple(runs[0]) == LEGACY_RUN_COLUMNS:
            message = f"{RUN_SECTION} — 試験ケースと同じ「前提」「手順」「期待結果」の3列を使う"
            messages.append(message)
            blocking.append(message)
    design_evidence = {}
    if phase == "requirements-definition":
        errors = check_requirement_sources(actual)
        if structured_requirements:
            errors.extend(check_requirement_ids(actual, mode))
        for section in (ADOPTED_REQUIREMENTS, "受け入れ条件（本番必須）"):
            for node in actual.get(section, []):
                if node.type != "table":
                    continue
                columns, *data = table_rows(node, split_ids=True)
                if columns not in (SPLIT_REQUIREMENT_COLUMNS, SPLIT_ACCEPTANCE_COLUMNS):
                    continue
                ids = set()
                for number, row in enumerate(data, 1):
                    if not any(row) or len(row) != len(columns):
                        continue
                    key, name = row[:2]
                    if key != item_id(key) or cell_error(key, required=True) or cell_error(name, required=True):
                        errors.append(f"{section} — {number}行目のIDと項目名を別々に記録する")
                    elif key in ids:
                        errors.append(f"{section} — IDが重複している。{key}")
                    ids.add(key)
        messages.extend(errors)
        blocking.extend(errors)
    if phase in {"basic-design", "detailed-design"}:
        errors, design_evidence = check_design_artifacts(phase, document, actual)
        messages.extend(errors)
        blocking.extend(errors)
    if phase == "basic-design":
        errors = check_basic_design_contracts(actual)
        messages.extend(errors)
        blocking.extend(errors)
    return DocumentInspection(actual, len(expected), messages, blocking, design_evidence)


def main() -> int:
    parser = argparse.ArgumentParser(description="RDCの標準テンプレートで作成した工程文書の記入状況を確認する。")
    parser.add_argument("phase", choices=sorted(document_templates()))
    parser.add_argument("document", type=Path)
    parser.add_argument("--mode", choices=("production", "poc"))
    args = parser.parse_args()
    try:
        inspection = inspect_document(args.phase, args.document, args.mode)
    except (OSError, ValueError) as error:
        parser.error(str(error))

    if inspection.messages:
        print(f"{args.document} — 記入状況の要確認 {len(inspection.messages)} 件", file=sys.stderr)
        for message in inspection.messages:
            print(f"- {message}", file=sys.stderr)
    else:
        print(f"{args.document} — 必須欄と補足欄の記入を確認（{inspection.section_count}項目）")
    if args.phase == "release":
        decision, blockers = release_publication(inspection.sections)
        if inspection.blocking and decision == "公開可":
            decision = "保留"
        print(f"文書の公開可否 {decision}")
        for blocker in blockers:
            print(f"- {blocker}")
    return int(bool(inspection.messages))


if __name__ == "__main__":
    sys.exit(main())
