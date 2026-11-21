"""Match selected test targets to declarations or a review of a registered original."""

import re
from collections import Counter, defaultdict
from collections.abc import Iterator
from pathlib import Path

from markdown_it.tree import SyntaxTreeNode

from check_document import (
    InlineHTMLText, MARKDOWN, STATUS_LABELS, cell_error, item_id, markdown_table_cells, node_text, read_sections,
    section_rows, table_rows, visible_text,
)


MARKDOWN_FILES = {".md", ".markdown"}
TEXT_FILES = {"", ".txt", ".text"}
MAP_HEADING = "試験対象IDの照合"
MAP_FIELDS = ["対象 ID", "上流資料", "資料の版（SHA-256）", "該当箇所", "照合状態", "照合者"]
DECLARATION = re.compile(r"^([^\s:：]+)[ \t]*[:：](.*)$")
UNSPECIFIED = re.compile(
    r"(?:(?:担当者?|照合者)?(?:未定|不明)|なし|未入力|未指定|unknown|pending)(?:[（(].*[）)])?", re.I
)


def concrete(value: str, placeholders: tuple[str, ...] = ()) -> bool:
    value = value.strip().rstrip("。．.!！?？…").strip()
    return (any(char.isalnum() for char in value) and not cell_error(value, required=True)
            and not UNSPECIFIED.fullmatch(value) and value not in placeholders)


def declaration_id(text: str) -> str:
    match = DECLARATION.fullmatch(text.strip())
    return match[1] if match and concrete(match[2].strip()) else ""


def paragraph_locations(inline: SyntaxTreeNode, targets: set[str], has_html: bool) -> Iterator[tuple[str, str]]:
    plain = []
    for part in inline.children:
        if part.type in {"hardbreak", "softbreak"}:
            plain.append("\n")
        elif part.type == "text":
            plain.append(part.content)
        elif part.type == "code_inline":
            plain.append(f"`{part.content}`")
    declared = {declaration_id(text) for text in "".join(plain).split("\n")} & targets
    source = inline.content.split("\n")
    if has_html:
        visible = Counter(declaration_id(text) for text in visible_text(inline.content).split("\n"))
        declared.intersection_update(visible)
    for index, text in enumerate(source):
        key = declaration_id(text)
        if key not in declared:
            continue
        if has_html:
            # HTML can hide line breaks. Verify that this exact source line contributes
            # a visible declaration, even when the same ID appears elsewhere.
            without_id = source.copy()
            without_id[index] = text.replace(key, "", 1)
            remaining = visible_text("\n".join(without_id)).split("\n")
            if sum(declaration_id(line) == key for line in remaining) >= visible[key]:
                continue
        yield key, f"{inline.map[0] + index + 1}行"


def custom_locations(
    node: SyntaxTreeNode, targets: set[str], html: InlineHTMLText
) -> Iterator[tuple[str, str]]:
    for child in node.children:
        if child.type in {"bullet_list", "ordered_list", "list_item"}:
            yield from custom_locations(child, targets, html)
            continue
        tags = [part.content for part in child.walk() if part.type in {"html_inline", "html_block"}]
        if child.type == "paragraph" and not html.hidden:
            yield from paragraph_locations(child.children[0], targets, bool(tags))
        for tag in tags:
            html.feed(tag)


def source_locations(
    path: Path, targets: set[str], heading: str, id_column: str
) -> tuple[bool, list[tuple[str, str]]]:
    """Return whether the standard section governs this file and each matching location."""
    suffix = path.suffix.lower()
    if suffix not in MARKDOWN_FILES | TEXT_FILES:
        return False, []
    try:
        content = path.read_text(encoding="utf-8-sig")
    except UnicodeDecodeError:
        return False, []
    if "\x00" in content:
        return False, []
    document = SyntaxTreeNode(MARKDOWN.parse(content))
    if suffix in MARKDOWN_FILES and any(
        node.type == "heading" and node.tag == "h2" and node_text(node) == heading
        for node in document.children
    ):
        sections = read_sections(path)
        tables = [node for node in sections[heading] if node.type == "table"]
        if len(tables) != 1 or table_rows(tables[0])[0].count(id_column) != 1:
            return True, []
        return True, [
            (key, f"「{heading}」／{id_column} {key}")
            for row in section_rows(sections, heading) if (key := item_id(row[id_column])) in targets
        ]
    return False, list(custom_locations(document, targets, InlineHTMLText()))


def section_hold(statement: str) -> bool:
    """Recognize a standalone status and its optional parenthesized reason."""
    parts = re.split(r"[（(]", statement, maxsplit=1)
    if parts[0] not in STATUS_LABELS:
        return False
    if len(parts) == 1:
        return True
    reason = parts[1]
    depth = 1
    for index, char in enumerate(reason):
        if char in "（(":
            depth += 1
        elif char in "）)":
            depth -= 1
            if depth == 0:
                return index == len(reason) - 1
    return True  # An unfinished reason still leaves the stated hold unresolved.


def review_rows(path: Path) -> dict[str, list[list[str]]]:
    if path.suffix.lower() not in MARKDOWN_FILES:
        raise ValueError("照合表には Markdown ファイルを指定する")
    sections = read_sections(path)
    nodes = sections.get(MAP_HEADING, [])
    for node in nodes:
        if node.type in {"paragraph", "blockquote"}:
            statement = visible_text(node_text(node)).strip().removesuffix("。").strip()
            if section_hold(statement):
                raise ValueError(f"照合表の「{MAP_HEADING}」の状態は {statement}。原本と照合表を再確認する")
    tables = [node for node in nodes if node.type == "table"]
    if len(tables) != 1 or table_rows(tables[0])[0] != MAP_FIELDS:
        raise ValueError(f"照合表の「{MAP_HEADING}」に所定の6列の表を1つ記録する")
    grouped = defaultdict(list)
    # The Markdown parser pads short rows and discards extra cells when rendering.
    start, end = tables[0].map
    for line in path.read_text(encoding="utf-8-sig").split("\n")[start + 2:end]:
        cells = markdown_table_cells(line)
        if cells:
            grouped[item_id(visible_text(cells[0]))].append(cells)
    return grouped


def reviewed_location(root: Path, key: str, rows: list[list[str]],
                      originals: dict[Path, str], standard: set[Path]) -> str:
    if len(rows) != 1:
        raise ValueError("照合表の対象 ID が重複している。原本の該当箇所を1行に特定する")
    if len(rows[0]) != len(MAP_FIELDS):
        raise ValueError("照合表の対象行を所定の6列で記録する")
    target, name, revision, place, state, reviewer = (
        value[1:-1].strip() if value.startswith("`") and value.endswith("`") else value
        for value in rows[0]
    )
    if visible_text(target).strip() != key:
        raise ValueError("照合表の対象 ID を単独で記録する")
    if state != "確認済み":
        raise ValueError(f"照合状態は「{state or '空欄'}」。原本を照合して「確認済み」を記録する")
    reference = Path(name)
    if not name or (reference.anchor and not reference.is_absolute()):
        raise ValueError("上流資料に原本のプロジェクト基準の相対パスまたは登録済みの絶対パスを記録する")
    path = (root / reference).resolve()
    if path not in originals:
        raise ValueError(f"上流資料 {name} は登録された原本にない")
    if path in standard:
        raise ValueError(f"標準資料 {name} の対象 ID は所定の章の ID 欄で照合する")
    version = originals[path]
    if not re.fullmatch(r"[0-9a-fA-F]{64}", revision) or revision.lower() != version.lower():
        raise ValueError(f"上流資料 {name} の版と一致しない。原本の SHA-256 {version}")
    place = visible_text(place).strip()
    reviewer = visible_text(reviewer).strip()
    if not concrete(place, ("該当箇所", "原本", "資料全体")):
        raise ValueError("原本のページ・シート・セル・項目名など、該当箇所を記録する")
    if not concrete(reviewer, ("照合者", "担当者", "確認者", "実際の確認者名または識別子")):
        raise ValueError("照合者の氏名または識別子を記録する")
    return f"手動照合済み {name} {place}（SHA-256 {version}、照合者 {reviewer}）"


def match_targets(root: Path, targets: list[str], sources: dict[str, str], heading: str,
                  id_column: str, map_name: str = "") -> tuple[dict[str, str], list[str]]:
    """Check selected IDs against originals fingerprinted by the gate. Never modify inputs."""
    selected = set(targets)
    map_path = (root / map_name).resolve() if map_name else None
    originals = {}
    standard = set()
    table_matches = defaultdict(list)
    declarations = defaultdict(list)
    candidates = []
    try:
        reviews = review_rows(map_path) if map_path else {}
        for name, version in sources.items():
            path = (root / name).resolve(strict=True)
            if path == map_path:
                continue
            originals[path] = version
            is_standard, locations = source_locations(path, selected, heading, id_column)
            if is_standard:
                standard.add(path)
            else:
                candidates.append(f"{name}（SHA-256 {version}）")
            matches = table_matches if is_standard else declarations
            for key, place in locations:
                matches[key].append(f"自動照合 {name} {place}（SHA-256 {version}）")
    except (OSError, ValueError) as error:
        return {}, [f"対象 ID {key} の照合を保留。{error}" for key in targets]

    notes = {}
    problems = []
    for key in targets:
        if key in reviews:
            try:
                notes[key] = reviewed_location(root, key, reviews[key], originals, standard)
            except (OSError, ValueError) as error:
                problems.append(f"対象 ID {key} は手動照合待ち。{error}")
        elif key in table_matches:
            notes[key] = "、".join(dict.fromkeys(table_matches[key]))
        elif len(declarations[key]) == 1:
            notes[key] = declarations[key][0]
        elif candidates:
            original_list = "、".join(candidates)
            problems.append(f"対象 ID {key} は手動照合待ち。原本の宣言を一意に照合できない。"
                            f"--target-map に該当箇所と確認結果を記録する。上流資料 {original_list}")
        else:
            problems.append(f"入力の「{heading}」に対象 ID {key} がない")
    return notes, problems
