"""Read approved decision clauses back from their declared, current artifact locations."""

import ast
import codecs
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
import hashlib
import io
import json
from pathlib import Path, PurePosixPath, PureWindowsPath
import posixpath
import re
import unicodedata
from xml.etree import ElementTree as ET
from zipfile import BadZipFile, ZipFile


IDENTIFIER = re.compile(r"(?<![\w-])([A-Za-z][A-Za-z0-9]*(?:-[A-Za-z]+)*-\d+(?:-\d+)*)(?![A-Za-z0-9_-])", re.ASCII)
NON_CONTENT = re.compile(
    r"(?:変更履歴|改訂履歴|更新履歴|決定履歴|課題管理表|課題一覧|決定(?:事項)?一覧|採用判断一覧|"
    r"回答原文|意思決定記録|参照資料|要求の情報源|記入例|使用例|設定例|サンプル|引用|変更前|旧仕様|旧案|"
    r"(?:^|\s)(?:例|参考|履歴|決定事項)(?:$|[\s:：・（(])|"
    r"\b(?:changelog|history|examples?|samples?|quotes?|decision log|issue log)\b)", re.I)
NON_FIELD = re.compile(r"根拠|参照先|証跡|備考|注記|採用理由|履歴|引用|変更前|確認事項|決定内容|回答原文")
STATE_ONLY = re.compile(r"(?:確認済(?:み)?|対応済(?:み)?|反映済(?:み)?|完了|確認した|合意済み|"
                        r"判断保留|保留|未回答|未定|未確認|検討中|確認待ち|回答待ち|要確認|"
                        r"pending|confirmed|TBD|TODO|N/A|[-—])(?:[（(].*[）)])?$", re.I)
UNDECIDED = re.compile(r"(?:は|を|[:=])(?:判断保留|保留|未定|未確定|別途決定|後日決定|検討中|回答待ち|要確認)$")
HELD = re.compile(r"(?:判断保留|保留|未定|未確定|未採用|検討中|回答待ち|要確認|TBD|TODO)(?:[（(].*)?$", re.I)
DEFERRED = re.compile(r"^(?:決定は後日|(?:後日|別途)(?:決定|検討|確認)|(?:次|後続)工程に持ち越[すし]|保留中)(?:する|予定)?$")
PRODUCT_VALUE = re.compile(r"(?:初期状態|注文状態|予約状態|表示(?:内容|文言|名)|状態(?:値|名)|ラベル|ステータス値)$")
TEXT = {".md", ".markdown", ".txt"}
AMOUNT = r"[-+]?\d+(?:\.\d+)?\s*(?:ミリ秒|時間|回|秒|分|日|件|人|ms|s|%)"
QUANTITY = re.compile(r"(?P<role>上限回数|下限回数|最大回数|最小回数|上限|下限|最大|最小|間隔)\s*"
                      rf"(?:は|が|を|[:=])?\s*(?P<before>{AMOUNT})|(?P<after>{AMOUNT})\s*(?:の)?(?P<interval>間隔)")
NAMED_LITERAL = re.compile(r"[^:=、。!?]+?(?:は|[:=])\s*[-+A-Za-z0-9_ァ-ヶー\u3400-\u9fff][A-Za-z0-9_.%ァ-ヶー\u3400-\u9fff-]*")
ALTERNATIVE = re.compile(r"または|又は|もしくは|若しくは|あるいは|或いは|選択肢|候補|対案|代案|不採用|"
                         r"(?:採用|承認|適用|判断|方針|提案)(?:判断|結果|状況)?(?:は|[:=])\s*(?:却下|否決|否定|撤回|未採用)")


def clean(value):
    return " ".join(unicodedata.normalize("NFKC", value).strip().strip("`*").split()).strip()


def decode_text(raw):
    """Read UTF-8 and BOM-identified Windows Unicode text without guessing a code page."""
    if raw.startswith((codecs.BOM_UTF32_LE, codecs.BOM_UTF32_BE)):
        return raw.decode("utf-32")
    if raw.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        return raw.decode("utf-16")
    return raw.decode("utf-8-sig")


def clauses(text):
    # A decimal point or a thousands separator is part of the approved number.
    return tuple(dict.fromkeys(clean(part).rstrip(".") for part in
                               re.split(r"[。；;、\n]|,(?!\d)|(?<!\d)\.\s+", text) if clean(part).rstrip(".")))


def outcomes(text):
    values = clauses(text)
    if not values or any(STATE_ONLY.fullmatch(v) or unresolved(v) or v.endswith("?") for v in values):
        raise ValueError("回答・決定内容に未決事項があります。決定責任者の回答または確定仕様を確認してください。")
    return values


def unresolved(text):
    key, _ = field_value(text)
    basic = re.sub(r"(?:です|します|する予定|予定です)$", "", text).strip()
    return (not PRODUCT_VALUE.search(key)
            and (HELD.fullmatch(basic) or UNDECIDED.search(basic) or DEFERRED.fullmatch(basic)
                 or re.search(r"(?:^|は|[:=])(?:回答保留|未回答|未決定|未確定|調整中|確認中|後日回答|別途回答|未指定)$", basic)))


@dataclass(frozen=True)
class Target:
    path: str
    anchor: str
    values: tuple

    def label(self):
        return self.path + ("#" if self.path and self.anchor else "") + self.anchor


def targets(value):
    found = []
    for line in value.splitlines():
        if not line.strip():
            continue
        location, _, selected = line.partition("←")
        location = location.strip().strip("`")
        if not location or ("←" in line and not selected.strip()):
            raise ValueError("反映先の各行に資料・位置と対応する決定内容を指定してください。")
        path, marker, anchor = location.partition("#")
        if marker or PurePosixPath(path).suffix or "/" in path and not re.search(r"\s/\s", path):
            if (not path or PureWindowsPath(path).anchor or "\\" in path or ".." in PureWindowsPath(path).parts
                    or PurePosixPath(path).as_posix() != path or (marker and not anchor.strip()) or "#" in anchor):
                raise ValueError(f"反映先には案件相対パスと有効な位置を指定してください。{location}")
            found.append(Target(path, anchor.strip(), clauses(selected)))
        else:
            for part in re.split(r"\s*(?:[、,・]|\s/\s)\s*", location):
                ids = IDENTIFIER.findall(part)
                if not part.strip() or len(ids) > 1:
                    raise ValueError(f"反映先の箇所を一件ずつ指定してください。{location}")
                found.append(Target("", ids[0] if ids else part.strip(), clauses(selected)))
    if not found:
        raise ValueError("反映先の案件相対パスと見出し、定義行またはセルを指定してください。")
    return found


def same_location(approved, actual):
    return ((not approved.path or approved.path == actual.path)
            and (not approved.anchor or approved.anchor == actual.anchor))


def heading_name(text):
    return re.sub(r"\s*\((?:本番|試作)?(?:必須|補足)\)$", "", clean(text)).strip()


def is_anchor(label, anchor):
    return (heading_name(label) == heading_name(anchor)
            or bool(IDENTIFIER.fullmatch(anchor) and re.match(re.escape(anchor) + r"(?:$|[^A-Za-z0-9_-])", label)))


def quantity_pair(match):
    role = match["role"] or match["interval"]
    raw = (match["before"] or match["after"]).replace(" ", "")
    number, unit = re.fullmatch(r"([-+]?\d+(?:\.\d+)?)(.+)", raw).groups()
    unit = {"ms": "ミリ秒", "s": "秒"}.get(unit, unit)
    if role != "間隔":
        role = "上限" if role.startswith(("最大", "上限")) else "下限"
        if unit == "回":
            role += "回数"
    return role, number + unit


ANSWER_END = re.compile(r"(?:でお願いします|(?:に|と)(?:設定|指定|決定)(?:します|する|してください)|"
                        r"(?:に|と)(?:します|する|してください)|です|である)$")
ASSIGNMENT = re.compile(r"([^:=、。!?]{1,80}?)\s*(?P<op>[:=]|については|は|を(?=.+?(?:に|と)(?:設定|指定|し)))\s*(.+)")
BOOL = {"true": "true", "on": "true", "有効": "true", "オン": "true", "はい": "true",
        "false": "false", "off": "false", "無効": "false", "オフ": "false", "いいえ": "false"}


def answer_value(value):
    value = ANSWER_END.sub("", clean(value)).strip().strip("「」『』“”").strip()
    correction = re.fullmatch(r".+?ではなく(?:て)?\s*(.+)", value)
    if correction:
        value = correction[1]
    if value.casefold() in BOOL:
        return BOOL[value.casefold()]
    if match := re.fullmatch(r"([-+]?\d+(?:\.\d+)?)(?:\s*(ms|s|ミリ秒|秒|分|時間|日|回|件|人|%))?", value):
        unit = match[2] or ""
        return str(Decimal(match[1]).normalize()) + {"s":"秒", "ms":"ミリ秒"}.get(unit, unit)
    return value


def answer_fields(text):
    values, explicit = {}, set()
    for clause in clauses(text):
        assignment = ASSIGNMENT.fullmatch(clause)
        quantities = list(QUANTITY.finditer(clause))
        if assignment and not QUANTITY.fullmatch(clause) and not assignment[1].strip().isdigit():
            key, value = clean(assignment[1]), answer_value(assignment[3])
            if key in {"理由", "背景", "参考", "補足", "根拠"}:
                continue
            # A timestamp or a URL in explanatory prose does not declare a field.
            timestamp = re.search(r"\d$", key) and re.match(r"\d{2}(?:\D|$)", value)
            if assignment["op"] == "=" or (assignment["op"] == ":" and not timestamp and not value.startswith("//")):
                explicit.add(key)
            values.setdefault(key, set()).add(value)
        for quantity in quantities:
            key, value = quantity_pair(quantity)
            tail = clause[quantity.end():].strip()
            correction = re.match(rf"ではなく(?:て)?\s*({AMOUNT})(?:です|とする|$)", tail)
            if correction:
                value = correction[1]
            value = answer_value(value)
            if not correction and re.search(r"では(?:ない|ありません|なく)|し(?:ない|ません)|せず|不採用|選択肢|候補", tail):
                value = None
            values.setdefault(key, set()).add(value)
            explicit.add(key)
    return values, explicit


def direct_values(text, key):
    result = set()
    for part in clauses(text):
        if key.endswith("先") and len(key) > 1:
            action = re.escape(key[:-1])
            recipient = re.fullmatch(r"(.+?)(?:宛てに|への|に|へ)" + action + r"(?:する|します|してください|をお願いします)", part)
            if recipient:
                result.add(answer_value(recipient[1]))
                continue
        if not ASSIGNMENT.fullmatch(part):
            result.add(answer_value(part))
    return result


def check_answer_quote(decision, quote):
    outcomes(quote)
    recorded, declared = answer_fields(decision)
    original, stated = answer_fields(quote)
    # Formal fields and quantities require evidence. Ordinary prose may summarize a reply.
    compare = declared | stated | (recorded.keys() & original.keys())
    for key in sorted(compare):
        expected, actual = recorded.get(key), original.get(key)
        if len(compare) == 1:
            expected = expected or direct_values(decision, key)
            actual = actual or direct_values(quote, key)
        if not expected or None in expected or len(expected) != 1 or expected != actual:
            raise ValueError(f"回答原文と決定欄で {key} の値または対象範囲が一致しません。"
                             "本人の回答と参照先を照合し、確定値を記録してください。未回答の項目は本人に確認してください。")


def sentence_values(sentence, topics):
    """Read bounded quantities from one affirmative statement about the selected operation."""
    sentence = clean(sentence)
    parts = clauses(sentence)
    if not QUANTITY.search(sentence):
        return parts
    # A field list can contain both quantities and an enum outcome in the same sentence.
    if len(parts) > 1 and all(NAMED_LITERAL.fullmatch(part) for part in parts):
        return [sentence] if ALTERNATIVE.search(sentence) else parts
    facts = []
    condition = operation = False
    for part in parts:
        matches = list(QUANTITY.finditer(part))
        if len(matches) != 1:
            return [sentence]
        match = matches[0]
        before, after = part[:match.start()].strip(), part[match.end():].strip()
        if before and not any(before in {t, t + "の", t + "は", t + "の設定は"} for t in topics):
            if not re.fullmatch(r"[^:、。=]*(?:時|場合)(?:は|には|に)", before):
                return [sentence]
            condition = True
        if after and after not in {"まで", "とする", "とします", "です"}:
            if not any(re.fullmatch(r"(?:で|まで|を上限に)?" + re.escape(t) + r"(?:する|します|を実施する)", after)
                       for t in topics):
                return [sentence]
            operation = True
        facts.append("=".join(quantity_pair(match)))
    return [*parts, *facts] if not condition or operation else [sentence]


def markdown_fields(raw, anchor, subject):
    """Only definitions and active sections count. An ID in a reference column is not a definition."""
    source = re.sub(r"<!--.*?(?:-->|$)", "", decode_text(raw), flags=re.S)
    headings, section_matches, fields = [], 0, []
    any_subheading = False
    fence = ""
    quoted = False
    html = ""
    headers = []
    previous = []
    for line in source.splitlines():
        if html:
            if re.search(rf"</{html}\s*>", line, re.I):
                html = ""
            continue
        if not fence and (tag := re.match(r"^ {0,3}<(pre|script|style|code|details|div|blockquote|template)(?:\s|>)", line, re.I)):
            if not re.search(rf"</{tag[1]}\s*>", line, re.I):
                html = tag[1]
            continue
        if not line.strip() or re.match(r"^ {0,3}#{1,6}\s", line):
            quoted = False
        if not fence and (quoted or line.lstrip().startswith(">")):
            quoted = True
            continue
        token = re.match(r"^ {0,3}(`{3,}|~{3,})(.*)$", line)
        if fence:
            if token and token[1].startswith(fence) and not token[2].strip():
                fence = ""
            continue
        if token:
            fence = token[1]
            continue
        if line.startswith(("    ", "\t")) or line.lstrip().startswith((">", "<")):
            continue
        title = re.match(r"^ {0,3}(#{1,6})\s+(.+?)\s*#*\s*$", line)
        if title:
            level, name = len(title[1]), heading_name(title[2])
            headings = [(n, h) for n, h in headings if n < level]
            headings.append((level, name))
            if not any(NON_CONTENT.search(h) for _, h in headings):
                any_subheading |= level > 1
                section_matches += int(is_anchor(name, anchor or subject))
            headers, previous = [], []
            continue
        if any(NON_CONTENT.search(h) for _, h in headings):
            continue
        # Quoted sentences and destinations are not artifact assertions.
        line = re.sub(r"「[^」]*」|『[^』]*』|“[^”]*”", "", line)
        line = re.sub(r"!?\[([^\]]*)\]\([^)]*\)", r"\1", line).strip()
        if NON_CONTENT.search(line) or re.match(r"^\[[^\]]+\]:", line):
            continue
        active = any(is_anchor(h, anchor or subject) for _, h in headings)
        root_text = not anchor and not any(level > 1 for level, _ in headings)
        if "|" in line:
            cells = [clean(c.replace(r"\|", "|")) for c in re.split(r"(?<!\\)\|", line.strip("|"))]
            if all(re.fullmatch(r":?-{3,}:?", c) for c in cells):
                headers = previous
                continue
            previous = cells
            if not headers or len(headers) != len(cells):
                continue
            if not (active or root_text or is_anchor(cells[0], anchor)):
                continue
            for index, cell in enumerate(cells[1:], 1):
                if NON_FIELD.search(headers[index]):
                    continue
                fields.extend((cell, f"{headers[index]}={cell}"))
                if len(cells) == 2:
                    fields.append(f"{cells[0]}={cell}")
        else:
            headers, previous = [], []
            line = re.sub(r"^(?:[-*+] |\d+[.)] )", "", line)
            if active or root_text:
                fields.append(line)
            elif anchor and (m := re.match(re.escape(anchor) + r"(?:\s*[:：]\s*|\s+)(.+)$", line)):
                fields.append(m[1])
    if section_matches > 1:
        raise ValueError(f"見出し {anchor or subject} が複数あります。対象の定義行を指定してください。")
    if not anchor and any_subheading:
        if not section_matches:
            raise ValueError("反映先に実際の見出しまたは定義行の ID を # の後に指定してください。")
        # A file with multiple sections must never inherit claims from the title or preamble.
        return markdown_fields(raw, subject, "")
    topics = {re.sub(r"(?:の)?(?:仕様|方針|条件|設定|処理)$", "", heading_name(t)) for t in (anchor, subject)}
    topics -= {""}
    statements = [part for value in fields for sentence in re.split(r"。|\n|<br\s*/?>", value, flags=re.I)
                  if sentence.strip() for part in sentence_values(sentence, topics)]
    if any(unresolved(s) for s in statements):
        raise ValueError(f"対象箇所に未確定または保留の状態があります。{anchor or subject}")
    return statements


def unique_pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"項目が重複しています。{key}")
        result[key] = value
    return result


def json_value(raw, pointer):
    if not pointer.startswith("/") or re.search(r"~(?![01])", pointer):
        raise ValueError("JSON の項目には / で始まる JSON Pointer を指定してください。")
    node = json.loads(raw, object_pairs_hook=unique_pairs, parse_float=Decimal)
    for segment in pointer[1:].split("/"):
        segment = segment.replace("~1", "/").replace("~0", "~")
        if NON_CONTENT.search(segment) or segment in {"回答・決定内容", "反映確認・証跡", "確認版", "判断根拠・参照先"}:
            raise ValueError(f"履歴・例示は設定の実値として使用できません。{pointer}")
        if isinstance(node, list) and re.fullmatch(r"0|[1-9]\d*", segment):
            node = node[int(segment)]
        elif isinstance(node, dict):
            node = node[segment]
        else:
            raise ValueError(f"JSON 項目がありません。{pointer}")
    return node


def python_value(raw, name):
    tree = ast.parse(raw)
    assignments = [n for n in tree.body if isinstance(n, (ast.Assign, ast.AnnAssign))
                   and any(isinstance(t, ast.Name) and t.id == name for t in
                           (n.targets if isinstance(n, ast.Assign) else [n.target]))]
    writes = [n for n in ast.walk(tree) if isinstance(n, ast.Name) and n.id == name and isinstance(n.ctx, (ast.Store, ast.Del))]
    if len(assignments) != 1 or len(writes) != 1:
        raise ValueError(f"Python の一意なモジュール定数の定義が必要です。{name}")
    return ast.literal_eval(assignments[0].value)


def workbook_value(raw, location):
    sheet, mark, address = location.rpartition("!")
    if not mark or NON_CONTENT.search(sheet) or not re.fullmatch(r"[A-Z]{1,3}[1-9][0-9]*", address):
        raise ValueError("Excel の対象シート名!セル番地を指定してください。")
    with ZipFile(io.BytesIO(raw)) as book:
        def xml(name):
            return ET.fromstring(book.read(name))
        sheets = [s for s in xml("xl/workbook.xml").findall(".//{*}sheet")
                  if s.get("name") == sheet and s.get("state", "visible") == "visible"]
        if len(sheets) != 1:
            raise ValueError(f"表示対象のシートを特定できません。{sheet}")
        relid = next((v for k, v in sheets[0].attrib.items() if k.endswith("}id")), "")
        rels = [r for r in xml("xl/_rels/workbook.xml.rels") if r.get("Id") == relid and r.get("TargetMode") != "External"]
        if len(rels) != 1:
            raise ValueError(f"シートの参照先を特定できません。{sheet}")
        target = rels[0].attrib["Target"]
        source = xml(posixpath.normpath(posixpath.join("xl", target)).lstrip("/"))
        column = 0
        for letter in re.match(r"[A-Z]+", address)[0]:
            column = column * 26 + ord(letter) - ord("A") + 1
        if any(c.get("hidden") in {"1", "true"} and int(c.get("min")) <= column <= int(c.get("max"))
               for c in source.findall(".//{*}col")):
            raise ValueError(f"対象列が非表示です。{location}")
        cells = [c for row in source.findall(".//{*}sheetData/{*}row") if row.get("hidden") not in {"1", "true"}
                 for c in row.findall("{*}c") if c.get("r") == address]
        if len(cells) != 1 or cells[0].find("{*}f") is not None:
            raise ValueError(f"対象セルの実値を特定できません。数式は再計算した検証資料と照合してください。{location}")
        cell = cells[0]
        kind = cell.get("t", "n")
        value = cell.findtext("{*}v")
        if kind in {"s", "inlineStr"}:
            if kind == "s":
                strings = xml("xl/sharedStrings.xml").findall("{*}si")
                if not value or not value.isdecimal():
                    raise ValueError(f"Excel の文字列を特定できません。{location}")
                item = strings[int(value)]
            else:
                item = cell.find("{*}is")
            if item is not None:
                return "".join(t.text or "" for t in [*item.findall("{*}t"), *item.findall("{*}r/{*}t")])
        if value is not None:
            if kind == "n":
                return Decimal(value)
            if kind == "b":
                return {"0": False, "1": True}[value]
            if kind == "str":
                return value
        raise ValueError(f"Excel の対象セルに照合可能な値がありません。{location}")


def field_value(text):
    """Interpret a field assignment or a named quantity without dropping qualifiers or units."""
    value = clean(text)
    if (match := QUANTITY.fullmatch(value)) and match["interval"]:
        return quantity_pair(match)
    explicit = re.fullmatch(r"(.+?)\s*(?:=|:|は)\s*(.+)", value)
    if explicit:
        return clean(explicit[1]), clean(explicit[2])
    quantity = re.fullmatch(r"([^=:\d]+?)([-+]?\d+(?:\.\d+)?(?:[A-Za-z%\u3040-\u30ff\u3400-\u9fff]+)?)", value)
    if quantity:
        return clean(quantity[1]), quantity[2]
    return "", value


def text_matches(clause, statements, anchor):
    def scoped(text):
        key, value = field_value(text)
        if anchor and key == anchor and QUANTITY.fullmatch(value):
            text = value
            key, value = field_value(text)
        if match := QUANTITY.fullmatch(text):
            return quantity_pair(match)
        return key, value

    key, value = scoped(clause)
    if anchor and (not key or key == anchor):
        explicit = {actual for s in statements for name, actual in [scoped(s)] if name == anchor}
        if explicit:
            return explicit == {value}
    if not key:
        return any(scoped(s) == ("", value) for s in statements)
    observed = set()
    for statement in statements:
        actual_key, actual = scoped(statement)
        if actual_key == key or (key == anchor and not actual_key):
            observed.add(actual)
    return observed == {value}


def scalar_matches(clause, scalar, anchor, bound, extension):
    key, expected = field_value(clause)
    if isinstance(scalar, (dict, list, tuple, set, bytes)) or scalar is None:
        return False
    name = anchor.rsplit("/", 1)[-1]
    if extension in {".py", ".json"} and re.fullmatch(r"[A-Za-z_]\w*", key, flags=re.ASCII) and name != key:
        return False
    if not (bound or not key or name == key):
        return False
    if expected.startswith('"') and expected.endswith('"'):
        return isinstance(scalar, str) and scalar == json.loads(expected)
    if re.fullmatch(r"[-+]?\d+(?:\.\d+)?(?:[eE][-+]?\d+)?", expected):
        return type(scalar) in {int, float, Decimal} and Decimal(str(scalar)) == Decimal(expected)
    if expected in {"true", "false"}:
        return isinstance(scalar, bool) and scalar == (expected == "true")
    return clean(str(scalar)) == expected


def problems(root, row, versions, decided_target=""):
    """Verify all approved clauses at the declared sites. The reviewer's prose supplies no facts."""
    try:
        approved = outcomes(row.get("回答・決定内容", ""))
        locations = targets(row.get("反映先", ""))
        for required in targets(decided_target) if decided_target else ():
            bindings = [loc for loc in locations if same_location(required, loc)]
            assigned = {part for loc in bindings for part in (loc.values or approved)}
            if not bindings or not set(required.values).issubset(assigned):
                raise ValueError(f"決定時の反映先または対応する決定内容が不足しています。{required.label()}")
        claimed = {part for loc in locations for part in (loc.values or approved)}
        if claimed != set(approved):
            raise ValueError("反映先の ← の右側に、登録済みの回答・決定内容の各文節を過不足なく指定してください。")
    except ValueError as exc:
        return [str(exc)]
    errors = []
    cache = {}
    for loc in locations:
        names = [loc.path] if loc.path else [name for name in versions if Path(name).suffix.lower() in TEXT]
        try:
            matches = []
            for name in names:
                if name not in versions:
                    raise ValueError(f"指定した原本が --evidence にありません。{name}")
                ext = Path(name).suffix.lower()
                reader = {".py": python_value, ".json": json_value, ".xlsx": workbook_value}.get(ext)
                if ext not in TEXT and not reader:
                    raise ValueError("自動照合に対応しない形式です。原本を実査し、該当箇所と実値を照合できる原本の出力を指定してください。")
                if name not in cache:
                    raw = (root / name).read_bytes()
                    if hashlib.sha256(raw).hexdigest() != versions[name]:
                        raise ValueError(f"原本の版が反映確認時と一致しません。{name}")
                    cache[name] = raw
                raw = cache[name]
                if ext in TEXT:
                    statements = markdown_fields(raw, loc.anchor, row.get("確認事項", ""))
                    if not statements:
                        continue
                    missing = [c for c in (loc.values or approved) if not text_matches(c, statements, loc.anchor)]
                else:
                    actual = reader(raw, loc.anchor)
                    missing = [c for c in (loc.values or approved) if not scalar_matches(c, actual, loc.anchor, loc.values, ext)]
                matches.append((name, missing))
            if len(matches) != 1:
                raise ValueError("原本の箇所を一意に特定できません。案件相対パス#見出し・定義行を指定してください。")
            name, missing = matches[0]
            if missing:
                raise ValueError(f"{name} の実値が決定内容と一致しません。{'、'.join(missing)}")
        except (OSError, ValueError, SyntaxError, KeyError, IndexError, TypeError, RuntimeError,
                InvalidOperation, BadZipFile, ET.ParseError) as exc:
            errors.append(f"{loc.label()} の反映を照合できません。{exc}")
    return errors
