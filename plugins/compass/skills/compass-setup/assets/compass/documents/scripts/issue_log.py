# /// script
# requires-python = ">=3.10"
# dependencies = []
# ///
"""Read and update the project decision ledger and its append-only event snapshots."""

import argparse
import hashlib
import io
import json
import os
import re
import sqlite3
import sys
import tempfile
from contextlib import closing, contextmanager
from dataclasses import dataclass
from pathlib import Path, PureWindowsPath

if __name__ == "__main__":
    sys.dont_write_bytecode = True
import decision_contents
import issue_store
from rdc_dates import DATE_TOKEN, display_date_field, display_datetime, iso_date as iso_day, jst_today


LEDGER = Path(".compass/records/issue-log.md")
TEMPLATE = Path(__file__).resolve().parents[2] / "workflow/issue-tracking/references/template.md"
CURRENT = "課題一覧"
HISTORY = "意思決定履歴"
ID = "課題 ID"
STATE = "状態"
SHARING = "共有範囲"
PRIVATE = "内部限定"
DEADLINE = "顧客向け回答期限"
DATE_FIELDS = ("記録日", "確認日", "回答・決定日", DEADLINE)
DATE_ANNOTATION = re.compile(r"([0-9]{4}/[0-9]{2}/[0-9]{2}(?: [0-9]{2}:[0-9]{2})?)<!--rdc-date:([^<>\r\n]+)-->")
COLUMNS = (
    ID, "発生フェーズ", STATE, "確認事項", "確認先", "確認日", "回答・決定日", "回答・決定内容",
    "判断根拠・参照先", "反映先", "反映確認・証跡", "影響する項目・範囲（補足）", "次の確認・対応予定（補足）",
    "作業 ID", "判断区分", "決定責任者", "判定工程", "判定時点", SHARING, "顧客向け確認事項",
    "顧客向け決定内容", DEADLINE, "顧客向け反映先", "確認版",
)
VISIBLE_COLUMNS = COLUMNS[:13]
EVENT_COLUMNS = (ID, "記録日", "操作", "記録者", "操作理由", "操作 ID", "入力SHA-256", *COLUMNS[1:])
MARKER = re.compile(r"<!-- rdc-issue-log:v1:([0-9a-f]{64}) -->")
PHASES = (
    "investigation", "requirements-definition", "basic-design", "detailed-design", "implementation",
    "unit-testing", "integration-testing", "system-testing", "release",
)
CHOICES = {
    STATE: ("未照会", "確認待ち", "対応待ち", "完了"),
    "判断区分": ("顧客判断", "開発判断", "事実確認"), "判定時点": ("着手前", "完了前"),
    "判定工程": PHASES, SHARING: ("顧客共有", PRIVATE),
}
EVENTS = {"register": "登録", "ask": "照会", "defer": "回答保留", "decide": "決定",
          "reflect": "反映", "reopen": "再検討", "update": "更新"}
EVENT_STATE = {"登録": "未照会", "照会": "確認待ち", "回答保留": "確認待ち", "決定": "対応待ち", "反映": "完了", "再検討": "未照会"}
BEFORE = {"照会": ("未照会", "確認待ち"), "決定": ("未照会", "確認待ち"), "回答保留": ("確認待ち",),
          "反映": ("対応待ち", "完了"), "再検討": ("確認待ち", "対応待ち", "完了")}
CLASSIFICATION = ("作業 ID", "発生フェーズ", "確認事項", "判断区分", "決定責任者", "判定工程", "判定時点")
METADATA = {*CLASSIFICATION, SHARING, "顧客向け確認事項", DEADLINE, *COLUMNS[11:13]}
DECISION = ("回答・決定内容", "判断根拠・参照先")
REFLECTION = ("反映先", "反映確認・証跡")
OUTCOME = ("確認先", "確認日", "回答・決定日", *DECISION, *REFLECTION, "確認版", "顧客向け決定内容", "顧客向け反映先")
PUBLIC_TEXT = ("顧客向け確認事項", "顧客向け決定内容", DEADLINE, "顧客向け反映先")
ALLOWED = {
    "register": METADATA, "ask": METADATA | {"確認先"}, "reopen": METADATA | {"確認先"},
    "defer": METADATA | {"確認先", "判断根拠・参照先"},
    "decide": METADATA | {"確認先", *DECISION, "顧客向け決定内容", "反映先"},
    "reflect": METADATA | {*REFLECTION, "顧客向け反映先"},
    "update": METADATA | {"確認先", "顧客向け決定内容", "顧客向け反映先"},
}
ALIASES = {"課題ID": ID, "ID": ID, "フェーズ": "発生フェーズ", "回答・決定": "回答・決定内容"}
ISSUE_ID = re.compile(r"Q-[0-9]{3,}")
DIRECT_REQUEST = re.compile(r"(?:[？?]|(?:ですか|ますか|でしょうか|ください|教えて|教えてほしい|お願いできるかな)[。！!]?)\s*[*_]*$")


def question_subject(row: dict[str, str]) -> str:
    public = row.get("顧客向け確認事項") if row.get(SHARING) == "顧客共有" else ""
    return " ".join((public or row.get("確認事項") or "台帳の確認事項").split())


def direct_questions(line: str):
    # A quoted draft ("…？"と後で質問する) is still unasked.
    for sentence in re.findall(r"[^。！？!?]+(?:[。！？!?]|$)", line):
        if (DIRECT_REQUEST.search(sentence) and sentence.count("「") <= sentence.count("」")
                and sentence.count("『") <= sentence.count("』")):
            yield sentence


def customer_question(row: dict[str, str]) -> str:
    subject = question_subject(row)
    question = subject if any(direct_questions(subject)) else f"「{subject}」について、どのように決定しますか？"
    return f"{row[ID]}　{question}"


def require_text(value: str, name: str) -> None:
    if (not value.strip() or value.strip().casefold() in {"-", "—", "tbd", "todo", "n/a", "未定"}
            or re.match(r"^(未確認|未実施|未確定|未記入|回答待ち|確認待ち|仮記入|判定不能)(?:$|[（(])", value)):
        raise ValueError(f"{name} に確認済みの具体的な内容が必要です。")


def annotated_date(source: str, shown: str) -> str:
    """Retain only a date token in a comment when its exact spelling cannot be recovered."""
    if source == shown:
        return shown
    # A free-text deadline historically accepted both calendar date spellings as literal input.
    original = source if " " in shown else "iso"
    return f"{shown}<!--rdc-date:{original}-->"


def display_row(row: dict[str, str], *, markdown: bool = False) -> dict[str, str]:
    result = row.copy()
    for name in DATE_FIELDS:
        if name not in row:
            continue
        source = row[name]
        if name == DEADLINE:
            result[name] = display_date_field(source, format_token=annotated_date if markdown else None)
            continue
        shown = display_datetime(source)
        if markdown and shown != source and " " in shown:
            shown = annotated_date(source, shown)
        result[name] = shown
    return result


def stored_date(name: str, value: str) -> str:
    if "<!--rdc-date:" in value:
        def restore(match):
            shown, source = match.groups()
            if source == "iso":
                source = iso_day(shown)
            if DATE_TOKEN.fullmatch(source) and source != shown and display_datetime(source) == shown:
                return source
            raise ValueError(f"{name} の表示と元の日時が一致しません。")

        restored, count = DATE_ANNOTATION.subn(restore, value)
        shown = DATE_ANNOTATION.sub(r"\1", value)
        display = display_date_field(restored) if name == DEADLINE else display_datetime(restored)
        if count != value.count("<!--rdc-date:") or display != shown:
            raise ValueError(f"{name} の表示と元の日時が一致しません。")
        return restored
    if name != DEADLINE and len(value) == 10 and "/" in value:
        try:
            return iso_day(value)
        except ValueError:
            pass  # Preserve unverified entries from old ledgers for the gate to diagnose.
    return value


def fields_object(pairs: list[tuple[str, str]]) -> dict[str, str]:
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"JSON の項目が重複しています。{key}")
        result[key] = value
    return result


def cells(line: str) -> list[str]:
    source = line.strip()
    parts, fragments = [], []
    start = 0
    for match in re.finditer(r"(\\*)(\||<br />)", source):
        slashes = len(match[1])
        fragments.extend((source[start:match.start()], "\\" * (slashes // 2)))
        if slashes % 2:
            fragments.append(match[2])
        elif match[2] == "<br />":
            fragments.append("\n")
        else:
            parts.append("".join(fragments))
            fragments.clear()
        start = match.end()
    parts.append("".join(fragments) + source[start:])
    if parts and not parts[0]:
        parts.pop(0)
    if parts and not parts[-1]:
        parts.pop()
    return [v.strip() for v in parts]


def row_line(columns, row, eol):
    def encode(value):
        def escape(match):
            token = "<br />" if match[2] == "\n" else "\\" + match[2]
            return match[1] * 2 + token

        return re.sub(r"(\\*)(\||<br />|\n)", escape, value.replace("\r\n", "\n").replace("\r", "\n"))

    values = (encode(row.get(key, "")) for key in columns)
    return "| " + " | ".join(values) + " |" + eol


@dataclass
class Table:
    start: int
    end: int
    columns: list[str]
    rows: list[dict[str, str]]
    heading: int | None


def find_tables(lines: list[str]) -> dict[str, Table]:
    """Locate managed tables only, leaving the rest of the Markdown document intact."""
    heading = ""
    heading_line = None
    seen = set()
    tables = {}
    fence = ""
    i = 0
    while i < len(lines):
        line = lines[i].rstrip("\r\n")
        i += 1
        marker = re.match(r"^ {0,3}(\x60{3,}|~{3,})(.*)$", line)
        if marker and not fence:
            fence = marker[1]
            continue
        if fence:
            if marker and marker[1].startswith(fence) and not marker[2].strip():
                fence = ""
            continue
        title = re.match(r"^ {0,3}##\s+(.+?)\s*$", line)
        if title:
            heading = re.sub(r"\s+#+$", "", title[1])
            heading_line = i - 1
            if heading.startswith(CURRENT + " <!-- rdc-issue-log:"):
                if not MARKER.fullmatch(heading[len(CURRENT):].strip()):
                    raise ValueError(issue_store.MISMATCH)
                heading = CURRENT
            if heading in {CURRENT, HISTORY}:
                if heading in seen:
                    raise ValueError(f"見出しが重複しています。{heading}")
                seen.add(heading)
            continue
        if "|" not in line:
            continue
        columns = [ALIASES.get(key, key) for key in cells(line)]
        # Early six-column ledgers may consist of a single table without an H2.
        section = heading or CURRENT
        if section not in {CURRENT, HISTORY} or ID not in columns:
            if section in {CURRENT, HISTORY} and any(ISSUE_ID.fullmatch(v) for v in columns):
                raise ValueError(f"{section} の表の外に課題行があります（{i}行）。")
            continue
        required = {ID, STATE}
        if section == HISTORY:
            required.update(("記録日", "操作", "記録者"))
        if section in tables or not required.issubset(columns) or "" in columns or len(set(columns)) != len(columns):
            raise ValueError(f"{section} の表または項目名に不足・重複があります（{i}行）。")
        if i >= len(lines):
            raise ValueError(f"{section} の表に区切りがありません。")
        divider = cells(lines[i])
        if len(divider) != len(columns) or any(not re.fullmatch(":?-{3,}:?", s) for s in divider):
            raise ValueError(f"{section} の表の区切りが正しくありません（{i + 1}行）。")
        start = i - 1
        i += 1
        rows = []
        while i < len(lines) and "|" in lines[i] and not lines[i].lstrip().startswith("#"):
            values = cells(lines[i])
            i += 1
            if len(values) != len(columns):
                raise ValueError(f"{section} の列数が一致しません（{i}行）。")
            if any(values):
                rows.append(dict(zip(columns, values)))
        tables[section] = Table(start, i, columns, rows, heading_line)
    if CURRENT not in tables or seen - tables.keys():
        raise ValueError("課題一覧または意思決定履歴の見出しに対応する表がありません。")
    return tables


def normalise(raw: dict[str, str], columns) -> dict[str, str]:
    row = dict.fromkeys(columns, "")
    row.update(raw)
    for name in DATE_FIELDS:
        if name in raw:
            row[name] = stored_date(name, raw[name])
    row[SHARING] = row[SHARING] or PRIVATE
    if not ISSUE_ID.fullmatch(row[ID]):
        raise ValueError(f"課題 ID が不正です。{row[ID]!r}")
    if row[STATE] not in CHOICES[STATE]:
        raise ValueError(f"{row[ID]} の状態が不正です。{row[STATE]!r}")
    for key, values in CHOICES.items():
        if row[key] and row[key] not in values:
            raise ValueError(f"{row[ID]} の {key} が不正です。{row[key]!r}")
    return row


def records(rows, events) -> tuple[list[dict[str, str]], list[dict[str, str]]]:
    current = [normalise(r, COLUMNS) for r in rows]
    by_id = {r[ID]: r for r in current}
    if len(by_id) != len(current):
        raise ValueError("課題一覧に重複する課題 ID があります。")
    history = []
    latest = {}
    operation_ids = set()
    for raw in events:
        event = normalise(raw, EVENT_COLUMNS)
        key, action = event[ID], event["操作"]
        if key not in by_id or action not in {*EVENTS.values(), "引継ぎ"}:
            raise ValueError(f"履歴の課題 ID・操作を確認してください。{key} {action}")
        iso_day(event["記録日"])
        require_text(event["記録者"], "記録者")
        operation_id, signature = event["操作 ID"], event["入力SHA-256"]
        if signature and not re.fullmatch("[0-9a-f]{64}", signature):
            raise ValueError(f"{key} の履歴の入力SHA-256が不正です。")
        if operation_id:
            if operation_id in operation_ids or not signature:
                raise ValueError(f"操作 ID の重複または入力SHA-256の欠落があります。{operation_id}")
            operation_ids.add(operation_id)
        if key in latest and action in {"登録", "引継ぎ"}:
            raise ValueError(f"{key} の初期記録が重複しています。")
        if action in EVENT_STATE and event[STATE] != EVENT_STATE[action]:
            raise ValueError(f"{key} の履歴の操作と状態が一致しません。{action}")
        if key in latest:
            old_status = latest[key][STATE]
            if old_status not in BEFORE.get(action, (event[STATE],)):
                raise ValueError(f"{key} の意思決定履歴の順序が不正です。{old_status} から {action}")
        latest[key] = event
        history.append(event)
    for key, event in latest.items():
        if any(by_id[key][column] != event[column] for column in COLUMNS):
            raise ValueError(f"{key} の課題一覧と最新の意思決定履歴が一致しません。編集内容を照合してください。")
    return current, history


@dataclass
class Document:
    lines: list[str]
    tables: dict[str, Table]
    token: str
    current: list[dict[str, str]]
    history: list[dict[str, str]]

    @classmethod
    def read(cls, path, source, *, for_update=False):
        lines = io.StringIO(source.decode("utf-8-sig"), newline="").readlines()
        tables = find_tables(lines)
        table = tables[CURRENT]
        marker = MARKER.search(lines[table.heading]) if table.heading is not None else None
        token = marker[1] if marker else ""
        current, history = records(table.rows, tables[HISTORY].rows if HISTORY in tables else [])
        if token or path.name == LEDGER.name:
            database = path.with_name(issue_store.DATABASE)
            saved = issue_store.load(database, token)
            if saved is not None:
                updates, events, pending = saved
                stored_current, history = records(updates, events)
                if (tuple(table.columns) != VISIBLE_COLUMNS or HISTORY in tables
                        or [[r[c] for c in VISIBLE_COLUMNS] for r in current]
                        != [[r[c] for c in VISIBLE_COLUMNS] for r in stored_current]):
                    raise ValueError("課題一覧と記録済みの版が一致しません。編集内容を照合してください。")
                current = stored_current
                if pending and for_update:
                    # A previous writer installed this Markdown and stopped before confirming it.
                    issue_store.published(database, token)
        return cls(lines, tables, token, current, history)


def read_ledger(path: Path) -> tuple[list[dict[str, str]], list[dict[str, str]]]:
    """Return current rows and chronological snapshots without creating or migrating files."""
    for attempt in range(3):
        source = read_bytes_if_present(path)
        try:
            if source is None:
                if path.name == LEDGER.name:
                    issue_store.load(path.with_name(issue_store.DATABASE), "")
                return [], []
            document = Document.read(path, source)
            return document.current, document.history
        except ValueError:
            # A concurrent writer can finish between reading Markdown and taking the SQLite snapshot.
            if attempt == 2 or read_bytes_if_present(path) == source:
                raise


def matches_compacted_digest(path: Path, digest: str) -> bool:
    """Recognize old whole-file gate evidence only for the exact bytes of an explicit conversion."""
    if not re.fullmatch(r"[0-9a-f]{64}", digest):
        return False
    try:
        source = path.read_bytes()
        document = Document.read(path, source)
        return bool(document.token and issue_store.matches_conversion(
            path.with_name(issue_store.DATABASE), document.token, digest, hashlib.sha256(source).hexdigest()))
    except (OSError, ValueError, sqlite3.Error):
        return False


def evidence_file(root: Path, name: str) -> Path:
    base = root.resolve()
    if ".." in PureWindowsPath(name).parts:
        raise ValueError(f"案件内の証跡ファイルを上位参照なしで指定してください。{name}")
    path = (base / name).resolve(strict=True)
    if not path.is_relative_to(base) or not path.is_file() or path in {
        (base / LEDGER).resolve(), (base / LEDGER).with_suffix(".lock").resolve(),
        (base / LEDGER).with_name(issue_store.DATABASE).resolve(),
    }:
        raise ValueError(f"案件内の証跡ファイルを指定してください。{name}")
    return path


def evidence_digest(root: Path, name: str) -> tuple[str, str]:
    path = evidence_file(root, name)
    digest = hashlib.sha256()
    with path.open("rb") as file:
        for chunk in iter(lambda: file.read(1024 * 1024), b""):
            digest.update(chunk)
    return path.relative_to(root.resolve()).as_posix(), digest.hexdigest()


def check_recorded_decision(row, event):
    if not event:
        return
    if row.get("回答・決定内容") != event.get("回答・決定内容"):
        raise ValueError("課題の回答・決定内容が決定時の記録と一致しません。決定履歴を照合してください。")
    if event.get("判断区分") == "顧客判断":
        reason = event.get("操作理由", "").rsplit("　回答原文「", 1)
        quote = reason[-1] if len(reason) > 1 else reason[0].removeprefix("回答原文「")
        if (len(reason) > 1 or quote != reason[0]) and quote.endswith("」"):
            decision_contents.check_answer_quote(event["回答・決定内容"], quote[:-1])


def reflection_problems(root: Path, row: dict[str, str], *, decided_target="", decision_event=None) -> list[str]:
    """Check each reviewed version, then compare the registered decision with its actual targets."""
    try:
        check_recorded_decision(row, decision_event)
    except ValueError as exc:
        return [str(exc)]
    try:
        versions = json.loads(row.get("確認版", ""), object_pairs_hook=fields_object)
        if not isinstance(versions, dict) or not versions:
            raise ValueError("反映資料がありません")
    except (TypeError, ValueError) as exc:
        return [f"確認版に反映資料と SHA-256 が必要です。{exc}"]
    problems = []
    for name, saved in versions.items():
        try:
            if (not name or Path(name).is_absolute() or PureWindowsPath(name).drive
                    or ".." in PureWindowsPath(name).parts
                    or not isinstance(saved, str) or not re.fullmatch("[0-9a-f]{64}", saved)):
                raise ValueError("案件相対パスと SHA-256 が必要です")
            relative, actual = evidence_digest(root, name)
            if relative != name or actual != saved:
                raise ValueError("反映確認時のパスまたは版と一致しません")
        except (OSError, RuntimeError, ValueError) as exc:
            problems.append(f"{name} の確認版を照合できません。{exc}")
    if not problems:
        problems = decision_contents.problems(root, row, versions, decided_target)
    return problems


def render_document(document, token):
    lines = document.lines.copy()
    table = document.tables[CURRENT]
    eol = re.search(r"\r\n|\r|\n", lines[table.start])[0]
    rows = ["| " + " | ".join(VISIBLE_COLUMNS) + " |" + eol,
            "| " + " | ".join(["---"] * len(VISIBLE_COLUMNS)) + " |" + eol]
    rows.extend(row_line(VISIBLE_COLUMNS, display_row(row, markdown=True), eol) for row in document.current)
    edits = [(table.start, table.end, rows)]
    # The old reader recognizes only the exact H2 name. It must reject a managed projection.
    marker = f"<!-- rdc-issue-log:v1:{token} -->"
    if table.heading is None:
        rows[:0] = [f"## {CURRENT} {marker}{eol}", eol]
    else:
        header = lines[table.heading]
        header = MARKER.sub(marker, header) if document.token else header.replace(CURRENT, f"{CURRENT} {marker}", 1)
        edits.append((table.heading, table.heading + 1, [header]))
    if history := document.tables.get(HISTORY):
        edits.extend(((history.heading, history.heading + 1, []), (history.start, history.end, [])))
    ended_with_newline = lines[-1].endswith(("\r", "\n"))
    for start, end, replacement in sorted(edits, reverse=True):
        lines[start:end] = replacement
    text = "".join(lines)
    return text if ended_with_newline else text.rstrip("\r\n")


def save_document(path, before, source, document, updates, additions, *, compact=False):
    # The first version imports every existing row, including non-standard columns and unkeyed events.
    change = issue_store.Revision.from_changes(
        document.token, updates if document.token else document.current,
        additions if document.token else [*document.history, *additions],
        hashlib.sha256(source).hexdigest() if compact else "",
    )
    encoding = "utf-8-sig" if source.startswith(b"\xef\xbb\xbf") else "utf-8"
    content = render_document(document, change.token).encode(encoding)
    database = path.with_name(issue_store.DATABASE)
    issue_store.stage(database, change, hashlib.sha256(content).hexdigest())
    replace_document(path, before, content)
    issue_store.published(database, change.token)


def compact_ledger(path):
    if not path.is_file():
        raise ValueError("変換する課題管理表がありません。")
    with ledger_lock(path):
        before = path.read_bytes()
        document = Document.read(path, before, for_update=True)
        if (not document.token and (tuple(document.tables[CURRENT].columns) != VISIBLE_COLUMNS
                                    or HISTORY in document.tables)):
            save_document(path, before, before, document, [], [], compact=True)
        return {"current": len(document.current), "history": len(document.history)}


def read_bytes_if_present(path):
    try:
        return path.read_bytes()
    except FileNotFoundError:
        return None


@contextmanager
def ledger_lock(path: Path):
    """Serialize updates and publication from this Markdown ledger across processes."""
    path.parent.mkdir(parents=True, exist_ok=True)
    # The operating system releases SQLite's reservation even after an interrupted writer.
    with closing(sqlite3.connect(path.with_suffix(".lock"), timeout=15)) as lock:
        lock.execute("BEGIN IMMEDIATE")
        yield


def replace_document(path: Path, before: bytes | None, content: bytes) -> None:
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".issue-log-", delete=False) as file:
        temporary = Path(file.name)
        try:
            file.write(content)
            file.flush()
            os.fsync(file.fileno())
        except BaseException:
            file.close()
            temporary.unlink(missing_ok=True)
            raise
    try:
        if read_bytes_if_present(path) != before:
            raise ValueError("読取り後に課題管理表が編集されました。最新版を確認して再実行してください。")
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def select_issue(current, history, key, fields, registering):
    if key and not ISSUE_ID.fullmatch(key):
        raise ValueError(f"課題 ID を Q-001 形式で指定してください。{key!r}")
    if not key and not registering:
        raise ValueError("この操作には --id が必要です。")
    if registering and not key:
        # A retry of an automatic registration must keep its ID even after a later decision.
        candidates = {r[ID] for r in [*current, *(e for e in history if e["操作"] == "登録")]
                      if all(r[c] == fields.get(c, "") for c in ("作業 ID", "確認事項"))}
        if len(candidates) > 1:
            raise ValueError("同じ作業 ID・確認事項が複数あります。--id を指定してください。")
        key = next(iter(candidates), None) or f"Q-{max((int(r[ID][2:]) for r in current), default=0) + 1:03d}"
    old = next((r for r in current if r[ID] == key), None)
    if old is None and not registering:
        raise ValueError(f"課題一覧に {key} がありません。")
    return key, old


def source_text(value: str, name: str) -> str:
    text = re.sub(r"<!--.*?(?:-->|$)", "", value, flags=re.S).strip().strip("。！？!?「」『』*_`").strip()
    require_text(text, name)
    if (not any(c.isalnum() for c in text)
            or text in {"未回答", "未送信", "未照会", "推測", "推定", "仮定", "質問予定", "確認予定", "回答なし"}):
        raise ValueError(f"{name} に確認済みの具体的な内容が必要です。")
    return text


def customer_contact(value: str) -> None:
    contact = source_text(value, "実際の回答元・確認先")
    if contact.casefold() in {"ai", "開発ai", "aiアシスタント", "codex", "chatgpt", "claude"}:
        raise ValueError("顧客判断の確認先には実際のユーザーまたは業務の権限者を指定してください。")


def reclassification_basis(root, fields, reason, quote, evidence):
    source_text(reason, "判断区分を変更する根拠・参照先（--reason）")
    source_text(quote, "委任または分類訂正の原文（--source-quote）")
    if not evidence:
        customer_contact(fields.get("確認先", ""))
        return reason, f"{reason}（{fields['確認先']}の委任原文「{quote}」）"
    if len(evidence) != 1:
        raise ValueError("分類訂正の引用元を --evidence で一件指定してください。")
    path = evidence_file(root, evidence[0])
    raw = path.read_bytes()
    if quote not in raw.decode("utf-8-sig").replace("\r\n", "\n").replace("\r", "\n"):
        raise ValueError("分類訂正の引用原文が指定した一次資料にありません。")
    relative = path.relative_to(root.resolve()).as_posix()
    return f"{reason}（{relative}）", f"{reason}（{relative}、SHA-256 {hashlib.sha256(raw).hexdigest()}、原文「{quote}」）"


def transition(row, op, fields, day, reason, evidence, root, answer_quote, decided_target="", decision_event=None):
    old_status = row[STATE]
    basis = ""
    event_reason = reason
    changing_kind = "判断区分" in fields and fields["判断区分"] != row["判断区分"]
    if op in {"update", "reopen"}:
        if op == "update" and changing_kind and old_status != "未照会":
            raise ValueError("照会・決定後の判断区分は、根拠を付けて reopen で変更してください。")
        if row["判断区分"] == "顧客判断" and fields.get("判断区分") in {"開発判断", "事実確認"}:
            basis, event_reason = reclassification_basis(root, fields, reason, answer_quote, evidence)
        elif answer_quote or evidence or "確認先" in fields:
            raise ValueError("更新・再検討の確認先、引用、証跡は顧客判断を再分類するときに指定してください。")
    if op not in {"register", "update", "reopen"} and changing_kind and (row["判断区分"] or op == "reflect"):
        raise ValueError("判断区分を変更する場合は、根拠を付けて別途 update または reopen で記録してください。")
    if op == "reopen":
        row.update(dict.fromkeys(OUTCOME, ""))
    sharing = fields.get(SHARING, row[SHARING]) or PRIVATE
    changed_sharing = sharing != row[SHARING]
    row.update(fields)
    if basis:
        row["判断根拠・参照先"] = basis
    if changed_sharing:
        row.update({name: fields.get(name, "") if sharing != PRIVATE else "" for name in PUBLIC_TEXT})
    if EVENTS[op] in BEFORE and old_status not in BEFORE[EVENTS[op]]:
        raise ValueError(f"{old_status} の課題には {EVENTS[op]} を適用できません。確定済みの判断の変更には reopen を使います。")
    gated = any(row[name] for name in ("作業 ID", "判定工程", "判定時点"))
    if op == "register":
        for key in CLASSIFICATION if gated else ("発生フェーズ", "確認事項"):
            require_text(row[key], key)
    if op == "ask":
        require_text(row["確認先"], "確認先")
        if row["判断区分"] == "顧客判断":
            customer_contact(fields.get("確認先", ""))
            source_text(reason, "実際に質問した発言・メール等の参照先（--reason）")
        row["確認日"] = day
    elif op == "defer":
        for key in ("確認先", "判断根拠・参照先"):
            require_text(fields.get(key, ""), key)
        if row["判断区分"] == "顧客判断":
            customer_contact(fields["確認先"])
            source_text(fields["判断根拠・参照先"], "判断保留の返答を受領した参照先")
        row["回答・決定日"] = day
        row["回答・決定内容"] = f"判断保留（{reason}）"
    elif op == "decide":
        require_text(row["判断区分"], "判断区分（顧客判断・開発判断・事実確認）")
        if gated:
            require_text(row["決定責任者"], "決定責任者")
        for key in DECISION:
            require_text(fields.get(key, ""), key)
        if gated:
            decision_contents.outcomes(fields["回答・決定内容"])
        if row["判断区分"] == "顧客判断":
            customer_contact(fields.get("確認先", ""))
            source_text(answer_quote, "顧客の回答原文（--answer-quote）")
            decision_contents.check_answer_quote(fields["回答・決定内容"], answer_quote)
            source_text(fields["判断根拠・参照先"], "回答を受領した発言・資料の参照先")
            event_reason = (reason + "　" if reason else "") + f"回答原文「{answer_quote}」"
        elif answer_quote:
            raise ValueError("--answer-quote は顧客判断の回答原文に指定してください。")
        row["回答・決定日"] = day
    elif op == "reflect":
        for key in (*DECISION, *REFLECTION):
            require_text(row[key], key)
        if gated:
            require_text(row["決定責任者"], "決定責任者")
        iso_day(row["回答・決定日"])
        if not evidence and gated:
            raise ValueError("反映を確認した資料を --evidence で指定してください。")
        files = dict(evidence_digest(root, name) for name in evidence)
        row["確認版"] = json.dumps(files, ensure_ascii=False, sort_keys=True) if files else ""
        if gated and (problems := reflection_problems(root, row, decided_target=decided_target, decision_event=decision_event)):
            raise ValueError(" ".join(problems))
    elif op == "update":
        if "顧客向け決定内容" in fields and old_status not in {"対応待ち", "完了"}:
            raise ValueError("顧客向け決定内容は決定後に更新してください。")
        if "顧客向け反映先" in fields and old_status != "完了":
            raise ValueError("顧客向け反映先は反映確認後に更新してください。")
    row[STATE] = EVENT_STATE.get(EVENTS[op], old_status)
    return normalise(row, COLUMNS), event_reason


def json_digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def deadline_spellings(fields):
    """Old operation digests included the original spelling of date-only customer deadlines."""
    try:
        day = iso_day(fields.get(DEADLINE, ""))
    except ValueError:
        return [fields]
    other = day if fields[DEADLINE] != day else display_datetime(day)
    return [fields, {**fields, DEADLINE: other}]


def legacy_replay(event, action, actor, specified_day, reason, fields, evidence_names):
    """Use recorded facts for events written before explicit operation keys existed."""
    if (event["操作"], event["記録者"], event["操作理由"]) != (action, actor, reason):
        return False
    if specified_day and specified_day != event["記録日"]:
        return False
    if any(event[name] != value for name, value in fields.items()):
        return False
    if action == "反映":
        try:
            return sorted(json.loads(event["確認版"])) == evidence_names
        except (TypeError, ValueError):
            return False
    return True


def apply_event(root, op, key, actor, specified_day, reason, fields, evidence, operation_id="", expected_revision=None,
                answer_quote=""):
    require_text(actor, "記録者")
    specified_day = iso_day(specified_day) if specified_day is not None else None
    day = specified_day or jst_today().isoformat()
    if operation_id:
        require_text(operation_id, "操作 ID")
    if op in {"reopen", "update", "defer"}:
        require_text(reason, "操作理由（--reason）")
    if op not in {"reflect", "update", "reopen"} and evidence:
        raise ValueError("--evidence は反映確認または顧客判断の分類訂正に指定します。")
    if not isinstance(fields, dict) or any(not isinstance(v, str) for v in fields.values()):
        raise ValueError("--fields には項目名と文字列値の JSON オブジェクトを指定してください。")
    unexpected = set(fields) - ALLOWED[op]
    if unexpected:
        raise ValueError(f"{op} に指定できない項目です。{', '.join(sorted(unexpected))}")
    fields = {k: v.strip().replace("\r\n", "\n").replace("\r", "\n") for k, v in fields.items()}
    for name in CLASSIFICATION:
        if name in fields:
            require_text(fields[name], name)
    evidence_names = sorted({Path(os.path.relpath(Path(os.path.abspath(root / name)), root)).as_posix()
                             for name in evidence})
    # Retried checks must identify the original evidence paths, even after their bytes change.
    variants = deadline_spellings(fields)
    tail = [evidence_names]
    if expected_revision is not None:
        tail.append(expected_revision)
    if answer_quote:
        tail.append({"回答原文": answer_quote})
    signatures = [json_digest([op, actor, specified_day, reason, variant, *tail]) for variant in variants]
    path = root / LEDGER
    def replay(current, prior):
        decision = next((e for e in reversed(prior) if e["操作"] == "決定"), None)
        if op == "decide" and current[STATE] in {"対応待ち", "完了"}:
            check_recorded_decision(current, decision)
        if op == "reflect" and current[STATE] == "完了" and current["判定工程"]:
            target = decision["反映先"] if decision else ""
            if problems := reflection_problems(root, current, decided_target=target, decision_event=decision):
                raise ValueError(" ".join(problems) + " 実物を確認後、同じ課題 ID に新しい --operation-id で reflect を記録してください。")
        return current

    with ledger_lock(path):
        before = read_bytes_if_present(path)
        original = before if before is not None else TEMPLATE.read_bytes()
        document = Document.read(path, original, for_update=True)
        current, history = document.current, document.history
        if operation_id:
            used = next((e for e in history if e["操作 ID"] == operation_id), None)
            if used:
                if used["入力SHA-256"] not in signatures or (key and used[ID] != key):
                    raise ValueError(f"操作 ID は異なる入力・課題で使用済みです。{operation_id}")
                return replay(next(row for row in current if row[ID] == used[ID]),
                              [e for e in history if e[ID] == used[ID]])
        key, old = select_issue(current, history, key, fields, op == "register")
        prior = [e for e in history if e[ID] == key]
        if not operation_id and any(
            e["入力SHA-256"] in signatures or (
                not e["入力SHA-256"] and expected_revision is None and not answer_quote
                and any(legacy_replay(e, EVENTS[op], actor, specified_day, reason, variant, evidence_names)
                        for variant in variants)
            ) for e in prior
        ):
            return replay(old, prior)
        if expected_revision is not None and (old is None or json_digest([old, prior]) != expected_revision):
            raise ValueError(f"{key} は指定した確認時点の版と一致しません。show --id で現在の判断を確認してください。")
        if op == "register" and old:
            registered = next((e for e in prior if e["操作"] == "登録"), old)
            if fields and any(all(registered[k] == v for k, v in variant.items()) for variant in variants):
                return old
            raise ValueError(f"{key} は別の内容で登録済みです。")
        if prior and day < prior[-1]["記録日"]:
            raise ValueError(f"{key} の最新履歴より前の日付では現在の状態を更新できません。")
        old_values = old if old else {**dict.fromkeys(COLUMNS, ""), ID: key, STATE: "未照会", SHARING: PRIVATE}
        decision = next((e for e in reversed(prior) if e["操作"] == "決定"), None)
        approved_target = old_values["反映先"] if old_values[STATE] == "対応待ち" else ""
        if decision:
            approved_target = decision["反映先"]
        new, event_reason = transition(old_values.copy(), op, fields, day, reason, evidence, root, answer_quote,
                                       approved_target, decision)
        context = {"記録日": day, "記録者": actor, "操作理由": event_reason}
        additions = []
        if old and not prior:
            additions.append({**old, **context, "操作": "引継ぎ", "操作理由": "既存行の更新前に確認した記載"})
        additions.append({**new, **context, "操作": EVENTS[op], "操作 ID": operation_id, "入力SHA-256": signatures[0]})
        if old:
            current[current.index(old)] = new
        else:
            current.append(new)
        save_document(path, before, original, document, [new], additions)
        return new


def main(argv=None):
    parser = argparse.ArgumentParser(description="全工程共通の課題と意思決定履歴を記録・参照する")
    commands = parser.add_subparsers(dest="op", required=True)
    compact = commands.add_parser("compact", help="既存の台帳を13列に変換して履歴を工程記録DBに保存する")
    compact.add_argument("--project", type=Path, default=Path.cwd())
    for op, title in {**EVENTS, "show": "現在と履歴を JSON で表示"}.items():
        cmd = commands.add_parser(op, help=title, aliases=["discover"] if op == "register" else [])
        cmd.add_argument("--project", type=Path, default=Path.cwd())
        cmd.add_argument("--id", help="課題 ID（登録時は自動採番、表示時は全件が既定）")
        if op == "show":
            continue
        cmd.add_argument("--actor", required=True, help="操作を記録した人または担当名")
        cmd.add_argument("--date", help="操作の日付 YYYY/MM/DD または YYYY-MM-DD（省略時は日本時間の当日）")
        cmd.add_argument("--fields", type=Path, help="日本語の項目名と文字列値を指定した UTF-8 JSON")
        cmd.add_argument("--reason", default="", help="顧客への照会は送信済みの質問の参照先、回答保留・再検討・項目更新は理由")
        cmd.add_argument("--operation-id", default="", help="今回の操作固有の ID。再送時には同じ ID を使う")
        cmd.add_argument("--if-revision", help="show --id の revision に一致する場合に更新する")
        if op == "reflect":
            cmd.add_argument("--evidence", action="append", default=[], help="照合した案件内のファイル（工程判定用は必須、複数可）")
        if op in {"update", "reopen"}:
            cmd.add_argument("--source-quote", dest="answer_quote", default="", help="顧客の委任または分類訂正の根拠となる原文")
            cmd.add_argument("--evidence", action="append", default=[], help="誤分類を訂正する場合に原文を照合する案件内のUTF-8資料")
        if op == "decide":
            cmd.add_argument("--answer-quote", default="", help="顧客判断に使う本人の回答原文（依頼文・会話・資料の該当箇所）")
    args = parser.parse_args(argv)
    try:
        if args.op == "compact":
            result = compact_ledger(args.project / LEDGER)
        elif args.op == "show":
            current, history = read_ledger(args.project / LEDGER)
            if args.id:
                current = [r for r in current if r[ID] == args.id]
                history = [r for r in history if r[ID] == args.id]
                if not current:
                    raise ValueError(f"課題一覧に {args.id} がありません。")
            result = {"current": [display_row(row) for row in current], "history": [display_row(row) for row in history]}
            if args.id:
                result["revision"] = json_digest([current[0], history])
        else:
            fields = json.loads(args.fields.read_text(encoding="utf-8-sig"), object_pairs_hook=fields_object) if args.fields else {}
            op = "register" if args.op == "discover" else args.op
            result = apply_event(args.project.resolve(), op, args.id, args.actor.strip(), args.date, args.reason.strip(),
                                 fields, getattr(args, "evidence", []), args.operation_id.strip(), args.if_revision,
                                 getattr(args, "answer_quote", "").strip().replace("\r\n", "\n").replace("\r", "\n"))
            result = display_row(result)
        output = json.dumps(result, ensure_ascii=False)
        try:
            output.encode(sys.stdout.encoding or "utf-8")
        except UnicodeEncodeError:
            output = json.dumps(result)
        print(output)
    except (OSError, RuntimeError, ValueError, sqlite3.Error) as exc:
        print(f"課題管理表を処理できません。{exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
