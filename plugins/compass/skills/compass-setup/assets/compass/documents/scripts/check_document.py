# /// script
# requires-python = ">=3.10"
# dependencies = ["markdown-it-py==4.0.0"]
# ///
"""Check the recorded fields of a completed RDC Markdown phase document."""

import argparse
import hashlib
import re
import sys
from collections import Counter
from dataclasses import dataclass
from html.parser import HTMLParser
from pathlib import Path

from markdown_it import MarkdownIt
from markdown_it.rules_block.table import escapedSplit
from markdown_it.tree import SyntaxTreeNode


PHASE_DIR = Path(__file__).resolve().parents[2] / "workflow" / "phase"
MARKDOWN = MarkdownIt("commonmark").enable("table")
MODE_LABELS = {"本番必須": "production", "試作必須": "poc"}
SECTION_LABEL = re.compile(r"（(必須|本番必須|試作必須|補足)）$")
STATUS_LABELS = (
    "該当なし", "対象外", "未確認", "未確定", "未実施", "判定不能", "要確認", "確認待ち",
    "保留", "未検証", "未判定", "実施不能",
)
TEST_OUTCOMES = ("合格", "不合格", "判定不能", "実施不能")
STATUS = re.compile(r"(" + "|".join(STATUS_LABELS) + r")[（(](.*)[）)]", re.DOTALL)
REQUIREMENT_SECTION = "要件との対応（必須）"
CONTRACT_SECTION = "要素間の契約（補足）"
CONTRACT_COLUMN = "契約 ID・項目名（該当時）"
SCREEN_REVIEW = "画面試作とフィードバック（補足）"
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
PLACEHOLDERS = {
    "", "-", "—", "―", "…", "...", "tbd", "n/a", "todo",
    "記入", "［記入］", "仮記入", "未記入", "未定", "理由", "理由を記載",
}


@dataclass
class DocumentInspection:
    sections: dict[str, list[SyntaxTreeNode]]
    section_count: int
    messages: list[str]
    blocking: list[str]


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
            if node.type == "table" and title in {RELEASE_CHECKS, RELEASE_DECISION, RELEASE_EXCEPTIONS}:
                # The parser pads short rows and drops extra cells, including conflicting decisions.
                start, end = node.map
                node.meta["release_rows"] = [markdown_table_cells(line) for line in lines[start + 2:end]]
            current.append(node)
    return sections


def table_rows(table: SyntaxTreeNode) -> list[list[str]]:
    rows = [
        [node_text(cell) for cell in row.children]
        for group in table.children
        for row in group.children
    ]
    return [rows[0], *table.meta.get("release_rows", rows[1:])]


def section_rows(
    sections: dict[str, list[SyntaxTreeNode]], title: str, *, all_tables: bool = False
) -> list[dict[str, str]]:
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


def digest(path: Path) -> str:
    sha256 = hashlib.sha256()
    with path.open("rb") as file:
        for chunk in iter(lambda: file.read(1024 * 1024), b""):
            sha256.update(chunk)
    return sha256.hexdigest()


def recorded_status(value: str) -> str | None:
    match = STATUS.fullmatch(value.strip().rstrip("。"))
    if match and match[2].strip().casefold() not in PLACEHOLDERS:
        return match[1]
    return None


def cell_error(value: str, required: bool) -> str | None:
    value = value.strip("`").strip()
    if value.casefold() in PLACEHOLDERS:
        return "空欄または仮記入"
    status = recorded_status(value)
    if status and required:
        return f"必須欄の具体的な内容が未確定（{status}）"
    is_status_field = any(
        value == label or value.startswith((f"{label}（", f"{label}("))
        for label in STATUS_LABELS
    )
    if not status and is_status_field:
        return "状態に理由を記録する"
    return None


class InlineHTMLText(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.hidden: list[str] = []
        self.parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attributes = dict(attrs)
        hidden_style = re.search(r"(?:^|;)\s*(?:display\s*:\s*none|visibility\s*:\s*(?:hidden|collapse))\b",
                                 attributes.get("style") or "", re.I)
        concealed = "hidden" in attributes or hidden_style or tag in {"script", "style", "template", "head", "title"}
        if tag in {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source", "track", "wbr"}:
            if tag == "br" and not self.hidden and not concealed:
                self.parts.append("\n")
        elif self.hidden or concealed:
            self.hidden.append(tag)

    def handle_endtag(self, tag: str) -> None:
        if self.hidden and self.hidden[-1] == tag:
            self.hidden.pop()


def visible_text(value: str) -> str:
    """Read inline Markdown labels and code, preserving case and visible line breaks."""
    html = InlineHTMLText()
    for token in MARKDOWN.parseInline(value)[0].children or []:
        if token.type == "html_inline":
            html.feed(token.content)
        elif not html.hidden and token.type in {"text", "code_inline"}:
            html.parts.append(token.content)
        elif not html.hidden and token.type in {"hardbreak", "softbreak"}:
            html.parts.append("\n")
    return "".join(html.parts)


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
    if not rows or rows[0] != headers:
        return ["テンプレートの列見出しを使う"]

    data = rows[1:]
    if RELEASE_FIELD in fixed_labels:
        data = [[visible_text(row[0]).strip(), *row[1:]] if row else [] for row in data]
    reason_column = headers.index("理由") if "理由" in headers else None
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
            error = cell_error(value, required and not conditional)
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
) -> list[str]:
    tables = [table_rows(node) for node in nodes if node.type == "table"]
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


def check_screen_review(
    expected: list[list[str]], sections: dict[str, list[SyntaxTreeNode]], mode: str | None
) -> list[str]:
    sources = section_rows(sections, "要求の情報源（必須）")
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
    requirements = {item_id(row.get("要件 ID・項目名", "")) for row in section_rows(sections, "要件一覧（必須）")}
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


def inspect_document(phase: str, document: Path, mode: str | None) -> DocumentInspection:
    expected = read_sections(PHASE_DIR / phase / "references" / "template.md")
    # A malformed release record can still contain an explicit NO-GO decision.
    duplicates: list[str] = []
    actual = read_sections(document, duplicate_errors=duplicates if phase == "release" else None)
    if phase == "release" and RELEASE_EXCEPTIONS not in actual:
        expected.pop(RELEASE_EXCEPTIONS, None)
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
            message = f"{title} — 見出しと記録がない"
            messages.append(message)
            if required:
                blocking.append(message)
            continue
        rows = table_rows(tables[0])
        errors = check_section(rows, actual[title], category, mode)
        messages.extend(f"{title} — {error}" for error in errors)
        if required:
            blocking.extend(
                f"{title} — {error}"
                for error in check_section(rows, actual[title], category, mode, required_only=True)
            )
    if phase == "basic-design":
        errors = check_basic_design_contracts(actual)
        messages.extend(errors)
        blocking.extend(errors)
    return DocumentInspection(actual, len(expected), messages, blocking)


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
