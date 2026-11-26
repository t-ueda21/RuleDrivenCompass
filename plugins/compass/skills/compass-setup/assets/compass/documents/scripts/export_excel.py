# /// script
# requires-python = ">=3.10"
# dependencies = ["markdown-it-py==4.0.0", "openpyxl==3.1.5", "pillow>=10.4,<14"]
# ///
"""Export each RDC Markdown document as its own Excel workbook."""

import argparse
import re
import sqlite3
import sys
from collections.abc import Iterator
from contextlib import nullcontext
from dataclasses import dataclass, replace
from hashlib import sha256
from math import ceil
from pathlib import Path
from tempfile import NamedTemporaryFile
from unicodedata import east_asian_width

from markdown_it import MarkdownIt
from markdown_it.tree import SyntaxTreeNode
from openpyxl import Workbook
from openpyxl.cell.cell import Cell
from openpyxl.packaging.custom import StringProperty
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from openpyxl.utils.exceptions import IllegalCharacterError
from openpyxl.worksheet.worksheet import Worksheet

sys.dont_write_bytecode = True
import defect_tracking as defects
import design_files as design
import excel_provenance
import issue_log
from check_document import node_text, table_rows, visible_text
from excel_figures import FigureBlock, figures_for, literal_figures, mermaid_block, place_image, set_figure_print_area
from issue_log import ledger_lock, read_ledger
from rdc_dates import display_date_field, iso_date


DOCUMENTS_DIR = Path(__file__).resolve().parents[1]
WORKFLOW_DIR = DOCUMENTS_DIR.parent / "workflow"
DEFECT_TEMPLATES = tuple(DOCUMENTS_DIR / "templates" / f"{phase}-defect-log.md" for phase in defects.PHASES)
MARKDOWN = MarkdownIt("commonmark").enable("table")
INVALID_SHEET_CHARACTERS = re.compile(r"[\[\]:*?/\\\x00-\x1f]")
INVALID_FILE_CHARACTERS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
WINDOWS_DEVICE_NAME = re.compile(r"(?:CON|PRN|AUX|NUL|COM[1-9¹²³]|LPT[1-9¹²³])", re.IGNORECASE)
SECTION_LABEL = re.compile(r"\s*（(?:必須|本番必須|試作必須|補足|該当時)）$")
LINE_BREAK = re.compile(r"<br\s*/?>", re.IGNORECASE)
DATE_FIELD = re.compile(r"日時|日付|時刻|期限|(?:作成|更新|改訂|実施|記録|確認|決定|発行|承認|開始|終了|登録|公開|発見|対応|有効)日")
UTC_LABEL = re.compile(r"\s*[（(]UTC[）)]", re.IGNORECASE)
DAY_FORMAT = 'yyyy"/"mm"/"dd'
MINUTE_FORMAT = DAY_FORMAT + ' hh:mm'
TITLE_SHEET = "タイトル"
REVISION_SHEET = "変更履歴"
TEMPLATE_PREFIX = "テンプレート_"
CUSTOMER_TITLE = "顧客確認事項一覧"
ISSUE_TITLE = "課題管理表"
DB_ANNEX_TITLE = "DB設計付表"
DB_MODEL_SECTION = "データモデル（必須）"
FIGURE_COLUMNS = {design.BASIC: "図の参照先（該当時）", design.FUNCTIONS: "シーケンス図", DB_MODEL_SECTION: "データモデル図"}
BODY_TEXT = "192532"
TABLE_LINE = Side(style="thin", color="ADBACA")
HEADER_LINE = Side(style="thin", color="DDE7F0")
HEADER_BORDER = Border(right=HEADER_LINE, bottom=TABLE_LINE)
DATA_BORDER = Border(bottom=TABLE_LINE)
INPUT_BORDER = Border(right=TABLE_LINE, bottom=TABLE_LINE)


@dataclass(frozen=True)
class TextBlock:
    text: str
    kind: str = "text"


@dataclass(frozen=True)
class TableBlock:
    rows: list[list[str]]


def figure_cell(parts: list[str | FigureBlock]) -> str:
    return "\n".join(p.strip() if isinstance(p, str) else f"{p.caption}（図を参照）" for p in parts
                     if not isinstance(p, str) or p.strip())


def document_table(node, source, section, figure_section, heading, versions):
    table = [row for group in node.children for row in group.children]
    rows = [[inline_text(cell) for cell in row.children] for row in table]
    figures = []
    if source and rows:
        headers = rows[0]
        column = FIGURE_COLUMNS.get(section) if section == figure_section else None
        for values, row in zip(rows[1:], table[1:]):
            cells = dict(zip(headers, row.children))
            applicable = any(values)
            if column and section == design.BASIC:
                decision = cells.get("適用判断")
                applicable = decision is not None and visible_text(node_text(decision)).strip() == "必要"
            if column and applicable and column not in cells:
                raise ValueError(f"{section} の「{column}」列を確認する。")
            caption = values[0]
            if any(mark in caption for mark in ("\n", ";", "<", "~~~", "```")):
                caption = ""
            for j, (label, cell) in enumerate(zip(headers, row.children)):
                raw = node_text(cell)
                if label == column and not applicable:
                    # A retired diagram may no longer exist. Its file reference can remain as historical text.
                    if design.bare_mermaid(LINE_BREAK.sub("\n", raw)) or "mermaid" in raw.casefold() and ("~~~" in raw or "```" in raw):
                        values[j] = "適用対象外"
                    continue
                if parts := literal_figures(raw, caption or label or heading or source.stem):
                    values[j] = figure_cell(parts)
                    figures.extend(p for p in parts if isinstance(p, FigureBlock))
                elif label == column:
                    kind = visible_text(node_text(row.children[0])) if section == design.BASIC else column
                    figures.extend(figures_for(source, cell, caption, declared=raw, kind=kind, versions=versions))
                else:
                    figures.extend(figures_for(source, cell, caption, diagram_column="図" in label, versions=versions))
    yield TableBlock(rows)
    yield from figures


def read_markdown(path: Path) -> SyntaxTreeNode:
    return SyntaxTreeNode(MARKDOWN.parse(path.read_text(encoding="utf-8-sig")))


def template_sources() -> list[Path]:
    """Follow the template links in the phase index in workflow order."""
    phase_dir = WORKFLOW_DIR / "phase"
    index = read_markdown(phase_dir / "README.md")
    sources = []
    for node in index.walk():
        if node.type != "link":
            continue
        target = node.attrGet("href")
        if isinstance(target, str) and target.endswith("/references/template.md"):
            source = (phase_dir / target).resolve()
            if source.parent.name != "references" or source.parent.parent.parent != phase_dir:
                raise ValueError(f"工程フォルダ外のテンプレートを参照している。{target}")
            sources.append(source)
    if not sources:
        raise ValueError("工程のREADMEにテンプレートへのリンクがない。")
    return [*sources, WORKFLOW_DIR / "issue-tracking" / "references" / "template.md", *DEFECT_TEMPLATES]


def inline_text(node: SyntaxTreeNode) -> str:
    if node.type == "softbreak":
        return " "
    if node.type == "hardbreak":
        return "\n"
    text = "".join(map(inline_text, node.children)) if node.children else node.content
    if node.type == "html_inline":
        if text.startswith("<!--"):
            return ""
        if LINE_BREAK.fullmatch(text):
            return "\n"
    if node.type in {"link", "image"}:
        target = node.attrGet("href" if node.type == "link" else "src")
        if target and (node.type == "image" or Path(target).suffix.lower() in design.MERMAID):
            return text or Path(target).stem
        if target and target != text:
            return f"{text} ({target})" if text else str(target)
    return text


def issue_headers(labels: list[str]) -> list[str]:
    names = [UTC_LABEL.sub("", label).strip() for label in labels]
    return [issue_log.ALIASES.get(name, name) for name in names]


@dataclass(frozen=True)
class IssueForm:
    lines: list[str]
    markdown_env: dict

    def table(self, node: SyntaxTreeNode, source: Path | None, versions=None) -> list[TextBlock | TableBlock | FigureBlock] | None:
        start, end = node.map
        labels = issue_log.cells(self.lines[start])
        columns = issue_headers(labels)
        if issue_log.ID not in columns or issue_log.STATE not in columns:
            return None
        extra = [name for name in columns if name not in issue_log.EVENT_COLUMNS]
        included = [(name, label) for name, label in zip(columns, labels)
                    if name in issue_log.VISIBLE_COLUMNS or name in extra]
        current = [list(issue_log.VISIBLE_COLUMNS)]
        notes = [[issue_log.ID, "項目", "内容"]]
        figures = []
        for line in self.lines[start + 2:end] or [""]:
            raw = dict(zip(columns, issue_log.cells(line)))
            ticket = raw.get(issue_log.ID, "")
            fields = {}
            for name, label in included:
                value = raw.get(name, "")
                if not value:
                    continue
                if source is not None and (parts := literal_figures(value, ticket or label)):
                    fields[name] = figure_cell(parts)
                    figures.extend(p for p in parts if isinstance(p, FigureBlock))
                    continue
                # Protect text already decoded by the ledger codec while interpreting Markdown links and styling.
                inline = value.replace("\\", "&#92;").replace("<br />", "&lt;br /&gt;").replace("\n", "<br />")
                cell = SyntaxTreeNode(MARKDOWN.parseInline(inline, self.markdown_env))
                fields[name] = date_field(label, inline_text(cell))
                if source is not None:
                    figures.extend(figures_for(source, cell, ticket, versions=versions))
            current.append([fields.get(name, "") for name in issue_log.VISIBLE_COLUMNS])
            notes.extend([ticket, name, fields.get(name, "")] for name in extra)
        result: list[TextBlock | TableBlock | FigureBlock] = [TableBlock(current)]
        if extra:
            result.extend([TextBlock("案件固有の項目", "h3"), TableBlock(notes)])
        return [*result, *figures]


def document_blocks(
    root: SyntaxTreeNode, depth: int = 0, *, source: Path | None = None, figure_section: str | None = None,
    issue_form: IssueForm | None = None, versions=None,
) -> Iterator[TextBlock | TableBlock | FigureBlock]:
    heading = ""
    section = ""
    for node in root.children:
        if node.type == "heading" and node.tag == "h2":
            section = inline_text(node)
        if issue_form is not None:
            name = SECTION_LABEL.sub("", section).strip()
            if name == issue_log.HISTORY:
                continue
            if node.type == "table" and name in {"", issue_log.CURRENT}:
                projected = issue_form.table(node, source, versions)
                if projected is not None:
                    yield from projected
                    continue
        if node.type in {"heading", "paragraph"}:
            text = inline_text(node)
            if source and node.type == "paragraph" and (parts := literal_figures(node_text(node), heading or source.stem)):
                for p in parts:
                    if isinstance(p, FigureBlock):
                        yield p
                    elif p.strip():
                        yield TextBlock(inline_text(SyntaxTreeNode(MARKDOWN.parseInline(p.strip()))))
                continue
            if node.type == "heading":
                heading = text
            yield TextBlock(text, node.tag if node.type == "heading" else "text")
            if source is not None:
                yield from figures_for(source, node, versions=versions)
        elif node.type == "table":
            yield from document_table(node, source, section, figure_section, heading, versions)
        elif node.type in {"bullet_list", "ordered_list"}:
            start = int(node.attrGet("start") or 1)
            for number, item in enumerate(node.children, start):
                blocks = list(document_blocks(item, depth + 1, source=source, figure_section=figure_section, versions=versions))
                if blocks and isinstance(blocks[0], TextBlock):
                    marker = f"{number}. " if node.type == "ordered_list" else "• "
                    blocks[0] = replace(blocks[0], text=f"{'  ' * depth}{marker}{blocks[0].text}")
                yield from blocks
        elif node.type == "blockquote":
            for block in document_blocks(node, depth, source=source, figure_section=figure_section, versions=versions):
                yield replace(block, kind="note") if isinstance(block, TextBlock) else block
        elif node.type in {"fence", "code_block"}:
            diagram = design.mermaid_source(node)
            if diagram is not None and source is not None:
                yield mermaid_block(diagram.encode(), heading or source.stem)
                continue
            if node.info.strip():
                yield TextBlock(node.info.strip(), "note")
            for line in node.content.splitlines():
                yield TextBlock(line, "code")
        elif node.type == "html_block" and not node.content.lstrip().startswith("<!--"):
            if source and (parts := literal_figures(node.content, heading or source.stem)):
                for part in parts:
                    if isinstance(part, FigureBlock):
                        yield part
                    elif part.strip():
                        yield TextBlock(part.strip())
            else:
                yield TextBlock(node.content.rstrip())


def workbook_layouts() -> dict[str, dict[str, list[str]]]:
    layouts = {}
    title = ""
    source = DOCUMENTS_DIR / "excel-sheets.md"
    for block in document_blocks(read_markdown(source)):
        if isinstance(block, TextBlock) and block.kind == "h2":
            title = block.text
        if not isinstance(block, TableBlock):
            continue
        if not title or title in layouts or block.rows[0] != ["シート", "対応する章"]:
            raise ValueError(f"Excelのシート構成の表を確認する。{title}")
        groups = {}
        assigned = set()
        for name, chapter_list in block.rows[1:]:
            chapters = [chapter.strip() for chapter in chapter_list.splitlines() if chapter.strip()]
            if (not name or name in groups or name in {TITLE_SHEET, REVISION_SHEET}
                    or not chapters or len(chapters) != len(set(chapters))
                    or assigned.intersection(chapters)):
                raise ValueError(f"Excelのシート構成に重複または空欄がある。{title}／{name}")
            groups[name] = chapters
            assigned.update(chapters)
        layouts[title] = groups
    return layouts


def unique_name(base: str, taken: set[str], limit: int) -> str:
    name = base[:limit].rstrip(" .'")
    number = 2
    while name.casefold() in taken:
        suffix = f" ({number})"
        name = base[:limit - len(suffix)].rstrip(" .'") + suffix
        number += 1
    return name


def unique_sheet_name(workbook: Workbook, title: str) -> str:
    base = INVALID_SHEET_CHARACTERS.sub(" ", title).strip(" .'") or "文書"
    if base.casefold() == "history":
        base = "History_"
    return unique_name(base, {name.casefold() for name in workbook.sheetnames}, 31)


def enclosing_project(directory: Path) -> Path | None:
    return next(
        (path for path in (directory, *directory.parents) if (path / ".compass/README.md").is_file()),
        None,
    )


def books_output(requested: Path | None, documents: list[Path]) -> tuple[Path, str | None]:
    cwd = Path.cwd().resolve()
    root = enclosing_project(cwd)
    if root is None:
        owners = {owner for doc in documents if (owner := enclosing_project(doc.parent)) is not None}
        if len(owners) > 1:
            raise ValueError("複数の案件を含む入力。books/ の保存先となるプロジェクト内で実行する。")
        framework = DOCUMENTS_DIR.parent
        standalone = framework.parent if not documents and framework.name == ".compass" else cwd
        root = next(iter(owners), standalone)
    books = root / "books"
    if books.resolve() != books or (books.exists() and not books.is_dir()):
        raise ValueError(f"プロジェクト直下の books/ の配置を確認する。{books}")
    if requested is None:
        return books, None

    requested = requested.expanduser()
    single = requested.suffix.casefold() == ".xlsx"
    base = books if single and requested.parent == Path(".") else root
    path = base / requested
    if path == books:
        return books, None
    if not single or path.parent != books:
        raise ValueError("Excelの保存先はプロジェクト直下の books/。-o を省略するか、books/ファイル名.xlsx を指定する。")
    device = WINDOWS_DEVICE_NAME.fullmatch(path.name.split(".", 1)[0].rstrip())
    if INVALID_FILE_CHARACTERS.search(path.name) or device:
        raise ValueError(f"books/ に保存できるファイル名を指定する。{path.name}")
    return books, path.name


def output_filename(
    title: str, taken: set[str], *, template: bool = False, name: str | None = None,
) -> str:
    if name is not None:
        if name.startswith(TEMPLATE_PREFIX) and not template:
            raise ValueError(f"「{TEMPLATE_PREFIX}」で始まるファイル名はRDCテンプレート専用。{name}")
        return TEMPLATE_PREFIX + name if template and not name.startswith(TEMPLATE_PREFIX) else name

    base = INVALID_FILE_CHARACTERS.sub(" ", title).strip(" .'") or "文書"
    if template:
        base = TEMPLATE_PREFIX + base
    elif base.startswith(TEMPLATE_PREFIX):
        base = "文書_" + base
    if WINDOWS_DEVICE_NAME.fullmatch(base.split(".", 1)[0].rstrip()):
        base = f"文書 {base}"
    stem = unique_name(base, taken, 100)
    taken.add(stem.casefold())
    return f"{stem}.xlsx"


def character_width(text: str) -> int:
    return sum(2 if east_asian_width(char) in {"W", "F"} else 1 for char in text)


def cell_text_width(text: str) -> int:
    return max(map(character_width, text.split("\n")))


def table_widths(tables: list[TableBlock]) -> list[int]:
    if not tables:
        return [92]
    columns = max(len(table.rows[0]) for table in tables)
    widths = [14] * columns
    for table in tables:
        for values in table.rows:
            for index, value in enumerate(values):
                widths[index] = max(widths[index], min(44, cell_text_width(value) + 4))
    return widths


def write_cell(cell: Cell, value: str, *, code_example: bool = False) -> None:
    if len(value) > 32767:
        raise ValueError("Excelの1セルに記録できる文字数を超えている。")
    if not code_example and design.BARE_DIAGRAM.search(value):
        raise ValueError(f"{cell.parent.title} の {cell.coordinate} に未描画の図定義がある。"
                         "原文を mermaid コードブロックまたは図ファイルで指定して再出力する。")
    if value:
        cell.value = value
        cell.data_type = "s"
    cell.alignment = Alignment(vertical="top", wrap_text=True)


def line_count(text: str, width: int) -> int:
    available_width = max(1, width - 3)
    return sum(max(1, ceil(character_width(line) / available_width)) for line in text.split("\n"))


def write_text(sheet: Worksheet, row: int, block: TextBlock, widths: list[int]) -> None:
    if len(widths) > 1:
        sheet.merge_cells(start_row=row, start_column=1, end_row=row, end_column=len(widths))
    cell = sheet.cell(row, 1)
    write_cell(cell, block.text, code_example=block.kind == "code")
    size = 16 if block.kind == "title" else 11
    color = BODY_TEXT
    fill = None
    bold = False
    supplemental = block.text.endswith(("（補足）", "（該当時）"))
    if block.kind == "title":
        color, bold = "FFFFFF", True
        fill = "364554" if supplemental else "18324D"
    elif block.kind.startswith("h"):
        fill = "EEF1F4" if supplemental else "D3E4F6"
        bold = True
    elif block.kind == "note":
        fill = "EEF3F8"
    elif block.kind == "code":
        fill = "F2F4F7"
    cell.font = Font(name="Yu Gothic", size=size, color=color, bold=bold)
    if fill:
        cell.fill = PatternFill("solid", fgColor=fill)
    lines = line_count(block.text, sum(widths) * 11 // size)
    sheet.row_dimensions[row].height = min(408, (size + 6) * lines + 6)


def write_table(sheet: Worksheet, row: int, block: TableBlock, widths: list[int]) -> int:
    rows = block.rows
    if len(rows) == 1:
        rows = [*rows, [""] * len(rows[0])]
    record_form = rows[0] == ["記録項目", "内容"]
    header_font = Font(name="Yu Gothic", size=11, color="FFFFFF", bold=True)
    label_font = Font(name="Yu Gothic", size=11, color=BODY_TEXT, bold=True)
    value_font = Font(name="Yu Gothic", size=11, color=BODY_TEXT)
    header_fill = PatternFill("solid", fgColor="304B63")
    label_fill = PatternFill("solid", fgColor="E7EDF5")
    input_fill = PatternFill("solid", fgColor="FFF1C9")
    white_fill = PatternFill("solid", fgColor="FFFFFF")
    stripe_fill = PatternFill("solid", fgColor="F4F6F9")
    for offset, values in enumerate(rows):
        header = offset == 0
        for column, value in enumerate(values, 1):
            cell = sheet.cell(row + offset, column)
            write_cell(cell, value)
            if not header:
                label = values[0] if record_form and column == 2 else rows[0][column - 1]
                # When the user types a date in a blank dedicated field, Excel uses the same style.
                # Mixed version/date fields can also contain numeric software versions.
                if DATE_FIELD.search(label) and "版" not in label and label != "日時表記":
                    cell.number_format = MINUTE_FORMAT if re.search("日時|時刻", label) else DAY_FORMAT
            if header:
                cell.font = header_font
                cell.fill = header_fill
                cell.border = HEADER_BORDER
                cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
            elif record_form and column == 1 and value:
                cell.font = label_font
                cell.fill = label_fill
                cell.border = DATA_BORDER
            else:
                cell.font = value_font
                if value:
                    cell.fill = stripe_fill if offset % 2 == 0 else white_fill
                    cell.border = DATA_BORDER
                else:
                    cell.fill = input_fill
                    cell.border = INPUT_BORDER
        lines = max(line_count(value, width) for value, width in zip(values, widths))
        sheet.row_dimensions[row + offset].height = min(408, 16 * lines + 8)
    return row + len(rows)


def displayed_table(table: TableBlock) -> TableBlock:
    headers = table.rows[0]
    rows = [[UTC_LABEL.sub("（日本時間）", h) if DATE_FIELD.search(h) else h for h in headers]]
    form = headers in (["記録項目", "内容"], ["項目", "内容"])
    for values in table.rows[1:]:
        if form:
            label, value = values
            rows.append([UTC_LABEL.sub("（日本時間）", label) if DATE_FIELD.search(label) else label,
                         date_field(label, value)])
        else:
            rows.append([date_field(label, value) for label, value in zip(headers, values)])
    return TableBlock(rows)


def date_field(label: str, value: str) -> str:
    if DATE_FIELD.search(label):
        return display_date_field(value, utc_if_unspecified=bool(UTC_LABEL.search(label)))
    return value


def add_sheet(
    workbook: Workbook, name: str, title: str, blocks: list[TextBlock | TableBlock | FigureBlock]
) -> None:
    sheet = workbook.create_sheet(unique_sheet_name(workbook, name))
    seen = set()
    unique_blocks = []
    for block in blocks:
        if isinstance(block, FigureBlock):
            if block.key in seen:
                continue
            seen.add(block.key)
        unique_blocks.append(block)
    blocks = [displayed_table(block) if isinstance(block, TableBlock) else block for block in unique_blocks]
    tables = [block for block in blocks if isinstance(block, TableBlock)]
    widths = table_widths(tables)
    if len(tables) == 1 and tables[0].rows[0] == ["記録項目", "内容"]:
        widths[1] = max(widths[1], 48)
    widest_image = max((b.display_size[0] for b in blocks if isinstance(b, FigureBlock)), default=0)
    # Calibri 11's Excel column-width unit is 7 pixels at 96 dpi. Extend past the data columns for wide drawings.
    extra_width = ceil(widest_image / 7) + 1 - sum(widths)
    while extra_width > 0:
        width = min(14, extra_width)
        widths.append(width)
        extra_width -= width
    for column, width in enumerate(widths, 1):
        sheet.column_dimensions[get_column_letter(column)].width = width
    sheet.sheet_view.showGridLines = False
    sheet.freeze_panes = "A2"
    write_text(sheet, 1, TextBlock(title, "title"), widths)

    row = 3
    figures = []
    previous = title
    for block in blocks:
        if isinstance(block, TableBlock):
            next_row = write_table(sheet, row, block, widths)
            issue_filter = name == issue_log.CURRENT and tuple(block.rows[0]) == issue_log.VISIBLE_COLUMNS
            if (len(tables) == 1 or issue_filter) and name != TITLE_SHEET:
                end_column = get_column_letter(len(block.rows[0]))
                sheet.auto_filter.ref = f"A{row}:{end_column}{next_row - 1}"
                if row <= 6:
                    issue_columns = ["課題 ID", "発生フェーズ", "状態"]
                    first_scroll_column = "D" if block.rows[0][:3] == issue_columns else "A"
                    sheet.freeze_panes = f"{first_scroll_column}{row + 1}"
            row = next_row + 1
        elif isinstance(block, FigureBlock):
            if previous == block.caption:
                caption_row = row - 1 if row > 3 else 1
            else:
                caption_row = row
                write_text(sheet, row, TextBlock(block.caption, "note"), widths)
                row += 1
            row = place_image(sheet, row, block)
            figures.append((caption_row, row - 2))
        else:
            write_text(sheet, row, block, widths)
            row += 1
        previous = block.text if isinstance(block, TextBlock) else None
    if widest_image:
        set_figure_print_area(sheet, widths, figures)


def add_content_sheets(
    workbook: Workbook,
    body: list[tuple[str, list[TextBlock | TableBlock | FigureBlock]]],
    layout: dict[str, list[str]],
) -> None:
    chapter_to_group = {chapter: name for name, chapters in layout.items() for chapter in chapters}
    groups = {name: [] for name in layout}
    other_sections = []
    for heading, content in body:
        group = chapter_to_group.get(SECTION_LABEL.sub("", heading))
        if group is None:
            other_sections.append((heading, content))
        else:
            groups[group].append((heading, content))

    for name, sections in groups.items():
        if not sections:
            continue
        if len(sections) == 1 and SECTION_LABEL.sub("", sections[0][0]) == name:
            heading, content = sections[0]
            add_sheet(workbook, name, heading, content)
            continue
        blocks = []
        for heading, content in sections:
            blocks.extend([TextBlock(heading, "h2"), *content])
        add_sheet(workbook, name, name, blocks)
    for heading, content in other_sections:
        add_sheet(workbook, SECTION_LABEL.sub("", heading), heading, content)


def database_annex(source: Path, tree: SyntaxTreeNode) -> Path | None:
    if source.resolve() == (WORKFLOW_DIR / "phase/detailed-design/references/template.md").resolve():
        return design.DB_TEMPLATE
    annex = None
    section = ""
    for node in tree.children:
        if node.type == "heading" and node.tag == "h2":
            section = inline_text(node)
        if section == design.DATABASE and node.type == "table":
            headers, *rows = table_rows(node)
            for values in rows:
                row = dict(zip(headers, values))
                if visible_text(row.get("適用判断", "")).strip() == "必要":
                    if annex is not None:
                        raise ValueError("DB設計付表の適用行が重複している。")
                    annex = design.annex_from_row(source, row)
    return annex


@dataclass(frozen=True)
class WorkbookSource:
    tree: SyntaxTreeNode
    title: str
    layout_title: str
    annex: Path | None
    digest: str
    issue_form: IssueForm | None = None

    @classmethod
    def read(cls, source: Path, layouts: dict[str, dict[str, list[str]]]):
        data = source.read_bytes()
        raw = data.decode("utf-8-sig").replace("\r\n", "\n").replace("\r", "\n")
        markdown_env = {}
        tree = SyntaxTreeNode(MARKDOWN.parse(raw, markdown_env))
        first = next(document_blocks(tree), None)
        if first is None:
            raise ValueError(f"出力できる文書の内容がない。{source}")
        titled = isinstance(first, TextBlock) and first.kind == "h1" and bool(first.text)
        title = first.text if titled else source.stem
        parts = title.rsplit(maxsplit=1)
        name = parts[-1] if parts else title
        if source.match(issue_log.LEDGER.as_posix()):
            name = ISSUE_TITLE
        elif not titled:
            # Early ledgers may start with a table and have neither a document title nor an H2.
            section = ""
            for block in document_blocks(tree):
                if isinstance(block, TextBlock) and block.kind == "h2":
                    section = SECTION_LABEL.sub("", block.text).strip()
                elif isinstance(block, TableBlock) and section in {"", issue_log.CURRENT}:
                    if {issue_log.ID, issue_log.STATE, "確認事項"}.issubset(issue_headers(block.rows[0])):
                        name = ISSUE_TITLE
                        break
        if name in {label + "不具合管理表" for label in defects.PHASES.values()}:
            layout_title = "不具合管理表"
        else:
            layout_title = name if name in layouts or name == DB_ANNEX_TITLE else title
        annex = database_annex(source, tree) if layout_title == "詳細設計書" else None
        form = IssueForm(raw.split("\n"), markdown_env) if layout_title == ISSUE_TITLE else None
        return cls(tree, title, layout_title, annex, sha256(data).hexdigest(), form)


def build_workbook(source: Path, layouts: dict[str, dict[str, list[str]]], *,
                   document: WorkbookSource | None = None) -> tuple[str, Workbook]:
    source = source.resolve()
    document = document or WorkbookSource.read(source, layouts)
    title, layout_title, annex = document.title, document.layout_title, document.annex
    if layout_title == DB_ANNEX_TITLE:
        raise ValueError(f"DB設計付表を収録する詳細設計書を入力に指定する。{source}")
    figure_section = {"基本設計書": design.BASIC, "詳細設計書": design.FUNCTIONS}.get(layout_title)
    versions = {source: document.digest}
    blocks = list(document_blocks(document.tree, source=source, figure_section=figure_section,
                                  issue_form=document.issue_form, versions=versions))
    if blocks and isinstance(blocks[0], TextBlock) and blocks[0].kind == "h1":
        blocks.pop(0)
    if annex is not None:
        annex_doc = WorkbookSource.read(annex, layouts)
        versions[annex] = annex_doc.digest
        extra = list(document_blocks(annex_doc.tree, source=annex, figure_section=DB_MODEL_SECTION, versions=versions))
        start = next((i for i, item in enumerate(extra)
                      if isinstance(item, TextBlock) and item.kind == "h2"), None)
        if start is None:
            raise ValueError(f"DB設計付表の章がない。{annex}")
        blocks.extend(extra[start:])

    intro: list[TextBlock | TableBlock | FigureBlock] = []
    sections: list[tuple[str, list[TextBlock | TableBlock | FigureBlock]]] = []
    current = intro
    for block in blocks:
        if isinstance(block, TextBlock) and block.kind == "h2":
            current = []
            sections.append((block.text, current))
        else:
            current.append(block)

    cover: list[TextBlock | TableBlock | FigureBlock] = []
    revisions: list[TextBlock | TableBlock | FigureBlock] = []
    revision_title = REVISION_SHEET
    body: list[tuple[str, list[TextBlock | TableBlock | FigureBlock]]] = []
    if intro:
        if all(isinstance(block, TextBlock) and block.kind == "note" for block in intro):
            cover.extend(intro)
        else:
            body.append((issue_log.CURRENT if layout_title == ISSUE_TITLE else "本文", intro))

    for heading, content in sections:
        name = SECTION_LABEL.sub("", heading).strip()
        if name in {"文書管理", "文書情報"}:
            cover.extend([TextBlock(heading, "h2"), *content])
        elif name in {REVISION_SHEET, "改訂履歴", "変更・レビュー履歴"}:
            if heading.endswith("（補足）"):
                revision_title = f"{REVISION_SHEET}（補足）"
            revisions.extend(content)
        else:
            body.append((heading, content))

    if not cover:
        cover.append(TableBlock([["記録項目", "内容"], ["文書版または更新日", ""]]))
    if not revisions:
        revisions.append(TableBlock([["版・日付", "変更理由・対象項目", "確認内容・結果", "参照先"]]))

    workbook = Workbook()
    workbook.remove(workbook.active)
    add_sheet(workbook, TITLE_SHEET, title, cover)
    add_sheet(workbook, REVISION_SHEET, revision_title, revisions)
    if layout_title == ISSUE_TITLE:
        issue_content = []
        notes = []
        for heading, content in body:
            if SECTION_LABEL.sub("", heading).strip() == issue_log.CURRENT:
                issue_content.extend(content)
            else:
                notes.extend([TextBlock(heading, "h2"), *content])
        add_sheet(workbook, issue_log.CURRENT, issue_log.CURRENT, [*issue_content, *notes])
    else:
        add_content_sheets(workbook, body, layouts.get(layout_title, {}))
    project = enclosing_project(source.parent) or source.parent
    for name, value in excel_provenance.document_properties(project, source, versions).items():
        workbook.custom_doc_props.append(StringProperty(name=name, value=value))
    return title, workbook


@dataclass
class SharedDecision:
    ticket: str
    day: str
    summary: str
    reference: str


def customer_history(public_ids: set[str], history: list[dict[str, str]]) -> tuple[TableBlock, TableBlock]:
    # Revoking sharing also withdraws earlier snapshots from later customer exports.
    last_private = {entry["課題 ID"]: index for index, entry in enumerate(history)
                    if entry.get("共有範囲") != "顧客共有"}
    changes: list[tuple[list[str], SharedDecision | None]] = []
    decisions: list[SharedDecision] = []
    last_decision: dict[str, SharedDecision] = {}
    decision_dates: dict[str, str] = {}
    for index, entry in enumerate(history):
        ticket = entry["課題 ID"]
        action = entry["操作"]
        day = entry["記録日"]
        if action in {"決定", "再検討"}:
            last_decision.pop(ticket, None)
            if action == "決定":
                decision_dates[ticket] = day
            else:
                decision_dates.pop(ticket, None)
        elif action == "引継ぎ" and entry["状態"] in {"対応待ち", "完了"} and entry.get("回答・決定内容"):
            # Importing the old record today does not make today its decision date.
            try:
                decision_dates[ticket] = iso_date(entry.get("回答・決定日", ""))
            except ValueError:
                decision_dates[ticket] = "未確認（旧台帳）"
        if ticket not in public_ids or index <= last_private.get(ticket, -1):
            continue
        if action == "照会" and entry.get("顧客向け確認事項") and entry.get("判断区分") == "顧客判断":
            changes.append(([day, ticket, "確認依頼"], None))
        if action not in {"決定", "更新", "反映"} or ticket not in decision_dates:
            continue
        summary = entry.get("顧客向け決定内容", "")
        reference = entry.get("顧客向け反映先", "") if entry["状態"] == "完了" else ""
        record = last_decision.get(ticket)
        if record is None:
            if not summary:
                continue
            record = SharedDecision(ticket, decision_dates[ticket], summary, reference)
            decisions.append(record)
            last_decision[ticket] = record
            changes.append(([day, ticket, "決定を記録" if action == "決定" else "決定を共有"], record))
        elif (record.summary, record.reference) != (summary, reference):
            record.summary, record.reference = summary, reference
            label = "反映先を確認" if action == "反映" else "共有内容を更新"
            changes.append(([day, ticket, label], record))
    revisions = [["日付", "課題 ID", "変更内容"]]
    revisions.extend(row for row, decision in changes if decision is None or decision.summary)
    published = [["課題 ID", "決定日", "決定内容", "反映先"]]
    published.extend([d.ticket, d.day, d.summary, d.reference] for d in decisions if d.summary)
    return TableBlock(revisions), TableBlock(published)


def customer_workbook(source: Path) -> Workbook:
    """Build a new workbook exclusively from approved public fields."""
    current, history = read_ledger(source)
    public = {row["課題 ID"]: row for row in current if row.get("共有範囲") == "顧客共有"}
    waiting = [["課題 ID", "確認事項・選択肢・影響", "回答期限"]]
    for ticket, row in public.items():
        if row["状態"] == "確認待ち" and row.get("判断区分") == "顧客判断":
            question = row.get("顧客向け確認事項", "").strip()
            if not question:
                raise ValueError(f"{ticket} — 顧客向け確認事項を記録する。")
            waiting.append([ticket, question, row.get("顧客向け回答期限", "")])
    revisions, decisions = customer_history(set(public), history)

    workbook = Workbook()
    workbook.remove(workbook.active)
    add_sheet(workbook, TITLE_SHEET, CUSTOMER_TITLE, [TableBlock([
        ["記録項目", "内容"], ["確認待ち", str(len(waiting) - 1)], ["決定履歴", str(len(decisions.rows) - 1)],
    ])])
    for name, table in ((REVISION_SHEET, revisions), ("確認待ち", TableBlock(waiting)), ("決定履歴", decisions)):
        drawings = []
        for row in table.rows[1:]:
            for i, value in enumerate(row):
                if parts := literal_figures(value, row[0]):
                    row[i] = figure_cell(parts)
                    drawings.extend(p for p in parts if isinstance(p, FigureBlock))
        add_sheet(workbook, name, name, [table, *drawings])
    return workbook


def save_workbook(workbook: Workbook, output: Path) -> None:
    output.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(dir=output.parent, suffix=".xlsx", delete=False) as file:
        temporary = Path(file.name)
    try:
        workbook.save(temporary)
        if excel_provenance.PROPERTY in workbook.custom_doc_props.names:
            excel_provenance.seal_workbook(temporary)
        temporary.replace(output)
    finally:
        temporary.unlink(missing_ok=True)


def export_internal(books: Path, filename: str | None, documents: list[Path], include_templates: bool) -> None:
    templates = []
    if include_templates or any(path.name == "template.md" for path in documents):
        templates = [path.resolve() for path in template_sources()]
    sources = [*templates, *documents] if include_templates else documents
    layouts = workbook_layouts()
    inputs = {}
    for source in dict.fromkeys(sources):
        if source.suffix.casefold() not in {".md", ".markdown"}:
            raise ValueError(f"Markdownファイルを指定する。{source}")
        inputs[source] = WorkbookSource.read(source, layouts)
    annexes = {document.annex for document in inputs.values() if document.annex is not None}
    books_to_export = {path: doc for path, doc in inputs.items() if path not in annexes}
    if filename is not None and len(books_to_export) != 1:
        raise ValueError("複数の文書は books/ に文書名で出力する。-o を省略する。")
    names: set[str] = set()
    exports = []
    for source, document in books_to_export.items():
        try:
            title, workbook = build_workbook(source, layouts, document=document)
        except (OSError, ValueError, IllegalCharacterError) as error:
            raise ValueError(f"{source} — {error}")
        template = (
            source in templates
            or source in DEFECT_TEMPLATES
            or (source.parent.parts[-3:] == (".compass", "documents", "templates")
                and source.name in {p.name for p in DEFECT_TEMPLATES})
            or source.match(".compass/workflow/phase/*/references/template.md")
            or source.match(".compass/workflow/issue-tracking/references/template.md")
        )
        destination = books / output_filename(title, names, template=template, name=filename)
        if destination.name.casefold() == f"{CUSTOMER_TITLE}.xlsx".casefold():
            raise ValueError(f"{destination.name} は --audience customer の出力用。")
        if destination.resolve() != destination or destination.is_dir():
            raise ValueError(f"books/ 直下の通常ファイルを指定する。{destination}")
        exports.append((destination, workbook))
    for destination, workbook in exports:
        save_workbook(workbook, destination)
        print(f"{destination.resolve()} に{len(workbook.worksheets)}シートを出力")


def main() -> None:
    parser = argparse.ArgumentParser(description="RDCのMarkdown文書をプロジェクト直下の books/ に１文書１ブックで出力する。")
    parser.add_argument("documents", nargs="*", type=Path, metavar="MARKDOWN")
    parser.add_argument("--templates", action="store_true", help="工程・課題管理・工程別不具合管理のテンプレートを出力する")
    parser.add_argument("--defects", action="store_true", help="単体・結合・総合の不具合管理表を試験履歴から3冊出力する")
    parser.add_argument("--audience", choices=("internal", "customer"), default="internal",
                        help="customer は案件台帳の共有可能な項目を顧客用ブックに出力する")
    parser.add_argument(
        "-o", "--output", type=Path, metavar="OUTPUT",
        help="既定は books/。単一文書はファイル名または books/ファイル名.xlsx を指定できる。",
    )
    args = parser.parse_intermixed_args()
    if args.audience == "internal" and not (args.templates or args.defects or args.documents):
        parser.error("Markdownファイル、--templates、--defects のいずれかを指定する。")
    try:
        documents = [path.expanduser().resolve() for path in args.documents]
        books, filename = books_output(args.output, documents)
        if args.audience == "customer":
            ledger = books.parent / ".compass/records/issue-log.md"
            if (args.templates or args.defects or not (books.parent / ".compass/README.md").is_file()
                    or ledger.resolve() != ledger or documents not in ([], [ledger])):
                parser.error("顧客向けExcelの入力は導入先の .compass/records/issue-log.md だけを指定する。")
            output = books / f"{CUSTOMER_TITLE}.xlsx"
            if filename not in (None, output.name) or output.resolve() != output or output.is_dir():
                parser.error(f"顧客向けExcelの保存先は books/{output.name}。")
            with ledger_lock(ledger):
                save_workbook(customer_workbook(ledger), output)
            print(f"{output} に顧客向けの4シートを出力")
            return
        root = books.parent
        old_ledger = root / defects.LEGACY_LEDGER
        export_all_defects = args.defects or old_ledger in documents
        ledger_paths = [root / path for path in defects.LEDGERS.values()]
        if export_all_defects:
            if filename is not None:
                parser.error("不具合管理表は工程別に3冊出力する。-o は books/ を指定するか省略する。")
            if not (root / ".compass/README.md").is_file():
                parser.error("不具合管理表の出力先は Compass の導入先プロジェクト。")
            defects.project(root)
            documents = [p for p in documents if p != old_ledger] + ledger_paths
        # Read the three projections and publish their workbooks from the same locked snapshot.
        lock = ledger_lock(old_ledger) if any(p in ledger_paths for p in documents) else nullcontext()
        with lock:
            export_internal(books, filename, documents, args.templates)
    except (OSError, ValueError, sqlite3.Error) as error:
        parser.error(str(error))


if __name__ == "__main__":
    main()
