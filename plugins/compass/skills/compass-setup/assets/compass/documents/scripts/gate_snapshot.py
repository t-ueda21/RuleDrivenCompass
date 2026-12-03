"""Read-only gate state and evidence checks shared by the phase CLI and final reports."""

import hashlib
import json
import re
import sqlite3
from collections import Counter
from contextlib import closing
from dataclasses import dataclass, field
from html.parser import HTMLParser
from pathlib import Path

import readiness
import phase_obligations
from issue_log import (
    CHOICES, LEDGER, PHASES, cells, customer_contact, customer_question, iso_day, matches_compacted_digest, read_ledger,
    reflection_problems, require_text,
)
from issue_store import has_revisions


TEST_PHASES = {"unit-testing", "integration-testing", "system-testing"}
ROW_EVIDENCE = "issue-rows-v1"
SCREEN_REVIEW = "画面試作とフィードバック（補足）"
DATABASE = Path(".compass/records/phase-gates.sqlite3")
DECISION_FIELDS = (
    "作業 ID", "確認事項", "判定工程", "判定時点", "判断区分", "決定責任者", "状態", "確認先",
    "回答・決定日", "回答・決定内容", "判断根拠・参照先", "反映先", "反映確認・証跡", "確認版",
)


STATUS_LABELS = (
    "該当なし", "対象外", "未確認", "未確定", "未実施", "判定不能", "要確認", "確認待ち",
    "保留", "未検証", "未判定", "実施不能",
)
STATUS = re.compile(r"(" + "|".join(STATUS_LABELS) + r")[（(](.*)[）)]", re.DOTALL)
PLACEHOLDERS = {
    "", "-", "—", "―", "…", "...", "tbd", "n/a", "todo",
    "記入", "［記入］", "仮記入", "未記入", "未定", "理由", "理由を記載",
}


@dataclass
class Gate:
    mode: str
    scope: list[str]
    targets: list[str]
    inputs: dict[str, str]
    status: str = "作業中"
    documents: dict[str, str] = field(default_factory=dict)
    evidence: dict[str, str] = field(default_factory=dict)
    issues: list[str] = field(default_factory=list)
    restart_required: bool = False
    note: str = ""
    updated: str = ""
    legacy_tests: bool = False
    target_checks: dict[str, str] | None = None
    release_review: str = ""
    publication: str = ""
    linked_issues: list[str] = field(default_factory=list)
    document_issues: list[str] = field(default_factory=list)
    entry_decisions: dict[str, str] = field(default_factory=dict)
    finish_decisions: dict[str, str] = field(default_factory=dict)
    screen_decisions: dict[str, str] | None = None
    external_entry: dict[str, int] | None = None
    external_finish: dict[str, int] | None = None
    external_refs: list[str] = field(default_factory=list)
    defect_checks: dict[str, dict] = field(default_factory=dict)
    design_inputs: dict[str, str] | None = None
    exclusion_decisions: dict[str, str] = field(default_factory=dict)
    change_plan: dict | None = None
    change_review: dict | None = None
    # Retain a discovered deadline across retries, including an unsuccessful finish.
    obligations: list[dict] = field(default_factory=list)
    obligation_inputs: list[str] = field(default_factory=list)
    obligation_evidence: dict[str, str] = field(default_factory=dict)
    decision_review_sources: list[str] | None = None
    decision_deadlines: dict[str, str] = field(default_factory=dict)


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

    def handle_data(self, data: str) -> None:
        if not self.hidden:
            self.parts.append(data)


def changed_files(root: Path, *snapshots: dict[str, str]) -> list[str]:
    saved_versions: dict[str, set[str]] = {}
    for files in snapshots:
        for name, saved in files.items():
            saved_versions.setdefault(name, set()).add(saved)

    problems = []
    for name, versions in saved_versions.items():
        is_ledger = name == LEDGER.as_posix()
        if is_ledger:
            # The individual versions of these rows are stored in the same Gate.
            versions.discard(ROW_EVIDENCE)
            if not versions:
                continue
        path = root / name
        try:
            mismatches = versions - {digest(path)}
            if mismatches and not (is_ledger and all(matches_compacted_digest(path, saved) for saved in mismatches)):
                problems.append(f"確認した版から変更された。{name}")
        except OSError:
            problems.append(f"確認した資料を読み取れない。{name}")
    return problems


def same_file_versions(root: Path, first: dict, second: dict) -> bool:
    """Compare recorded snapshots, accepting the exact Markdown conversion for the ledger alone."""
    if first == second:
        return True
    ledger = LEDGER.as_posix()
    if first.keys() != second.keys() or any(first[key] != second[key] for key in first if key != ledger):
        return False
    versions = (first.get(ledger), second.get(ledger))
    if not all(isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value) for value in versions):
        return False
    return not changed_files(root, {ledger: first[ledger]}, {ledger: second[ledger]})


def changed_decisions(saved: dict[str, str], current: dict[str, str], command: str) -> list[str]:
    return [
        f"課題 {key} が前回の判定時から変わった。{command} で再判定する"
        for key in sorted(saved.keys() | current.keys()) if saved.get(key) != current.get(key)
    ]


def legacy_screen_tickets(root: Path, documents: dict[str, str]) -> set[str]:
    """Recover references from the specific screen-review table in a pre-snapshot gate."""
    tickets = set()
    for name in documents:
        section = False
        column = None
        fence = ""
        for line in (root / name).read_text(encoding="utf-8-sig").splitlines():
            marker = re.match(r"^ {0,3}(`{3,}|~{3,})(.*)$", line)
            if marker and not fence:
                fence = marker[1]
                continue
            if fence:
                if marker and marker[1].startswith(fence) and not marker[2].strip():
                    fence = ""
                continue
            heading = re.match(r"^ {0,3}##[ \t]+(.+?)\s*$", line)
            if heading:
                section = re.sub(r"\s+#+$", "", heading[1]) == SCREEN_REVIEW
                column = None
            elif section and "|" in line:
                record = cells(line)
                if "課題 ID" in record:
                    column = record.index("課題 ID")
                elif column is not None and len(record) > column:
                    key = re.split(r"[\s:：]+", record[column].strip("` "), maxsplit=1)[0]
                    if re.fullmatch(r"Q-[0-9]{3,}", key):
                        tickets.add(key)
    return tickets


def completion_problems(root: Path, row: dict[str, str], *, decision_event=None) -> list[str]:
    key = row["課題 ID"]
    fields = ["決定責任者", "回答・決定内容", "判断根拠・参照先", "反映先", "反映確認・証跡"]
    if row["判断区分"] == "顧客判断":
        fields.append("確認先")
    missing = []
    for name in fields:
        visible = InlineHTMLText()
        visible.feed(re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", row.get(name, "")))
        text = "".join(visible.parts).strip("`*_ ")
        try:
            if name == "確認先":
                customer_contact(text)
            else:
                require_text(text, name)
        except ValueError:
            missing.append(name)
            continue
        if not any(char.isalnum() for char in text) or cell_error(text, required=True):
            missing.append(name)
    if row["判断区分"] not in CHOICES["判断区分"]:
        missing.append("判断区分")
    try:
        iso_day(row.get("回答・決定日", ""))
    except ValueError:
        missing.append("回答・決定日")
    problems = [f"課題 {key} の完了根拠が不足している。{'、'.join(missing)}"] if missing else []
    target = (decision_event or {}).get("反映先", "")
    problems.extend(f"課題 {key} — {problem}" for problem in
                    reflection_problems(root, row, decided_target=target, decision_event=decision_event))
    return problems


@dataclass
class IssueDecisions:
    """Read one consistent ledger for the work and snapshot the decisions used by each gate."""

    root: Path
    work_id: str
    by_id: dict[str, dict[str, str]]
    revisions: Counter[str]
    error: str = ""
    verified: dict[str, list[str]] = field(default_factory=dict)
    decision_events: dict[str, dict] = field(default_factory=dict)

    @classmethod
    def read(cls, root: Path, work_id: str) -> "IssueDecisions":
        try:
            current, history = read_ledger(root / LEDGER)
        except (OSError, ValueError) as error:
            return cls(root, work_id, {}, Counter(), f"課題管理表を確認できない。{error}")
        return cls.from_rows(root, work_id, current, history)

    @classmethod
    def from_rows(cls, root: Path, work_id: str, current: list[dict], history: list[dict]) -> "IssueDecisions":
        # A repeated decision after reopening requires review even if the answer is identical.
        revisions = Counter(e["課題 ID"] for e in history if e["操作"] in {"再検討", "決定", "反映"})
        events = {e["課題 ID"]: e for e in history if e["操作"] == "決定"}
        return cls(root, work_id, {row["課題 ID"]: row for row in current}, revisions, decision_events=events)

    def version(self, row: dict[str, str], fields: tuple[str, ...]) -> str:
        values = [self.revisions[row["課題 ID"]], *(row.get(key, "") for key in fields)]
        return hashlib.sha256(json.dumps(values, ensure_ascii=False).encode("utf-8")).hexdigest()

    def scoped_ids(self, phase: str) -> set[str]:
        return {key for key, row in self.by_id.items()
                if row.get("作業 ID") == self.work_id and row.get("判定工程") == phase}

    def remember_deadlines(self, phase: str, gate: Gate):
        for key in self.scoped_ids(phase):
            timing = self.by_id[key].get("判定時点", "")
            if timing == "着手前" or key not in gate.decision_deadlines:
                gate.decision_deadlines[key] = timing

    def exclusion_versions(self, tickets: set[str]) -> dict[str, str]:
        fields = ("状態", "判断区分", "決定責任者", "確認先", "回答・決定日", "回答・決定内容", "判断根拠・参照先")
        return {key: self.version(self.by_id[key], fields) if key in self.by_id else "" for key in tickets}

    def check(self, phase: str, gate: Gate, *, finish: bool, obligations=()) -> tuple[dict[str, str], list[str]]:
        saved = gate.finish_decisions if finish else gate.entry_decisions
        if self.error:
            return saved.copy(), [self.error]
        scoped = self.scoped_ids(phase)
        # Retain previously checked IDs even when the row or the ledger disappears.
        required = scoped | set(gate.linked_issues) | saved.keys() | gate.decision_deadlines.keys() | set(obligations)
        references = set(gate.document_issues)
        if finish:
            required.update(references)
        due_references = {key for key in references if self.by_id.get(key, {}).get("判定工程") == phase}
        required.update(due_references)
        versions = {}
        problems = []
        for key in sorted(required):
            row = self.by_id.get(key)
            if row is None:
                versions[key] = ""
                problems.append(f"課題 {key} を課題管理表で特定できない。登録先と ID を確認する")
                continue
            if (key not in scoped and key not in gate.linked_issues and key not in due_references
                    and key not in obligations and key not in gate.decision_deadlines):
                if key in references:
                    # A registered handoff remains visible; its decision is due in another phase.
                    continue
                if row.get("作業 ID") and row.get("判定工程"):
                    # Reassignment invalidates the old snapshot; a fresh review adopts the new scope.
                    continue
                problems.append(f"課題 {key} の作業 ID または判定工程が変わった。適用先を確認する")
            timing = row.get("判定時点") or ("完了前" if key in gate.linked_issues else "")
            if gate.decision_deadlines.get(key) == "着手前":
                timing = "着手前"
            if timing == "完了前" and not finish and key not in obligations:
                continue
            versions[key] = self.version(row, DECISION_FIELDS)
            if timing not in {"着手前", "完了前"}:
                problems.append(f"課題 {key} の判定時点を確認する")
            state = row.get("状態", "")
            if state == "未照会" and row.get("判断区分") == "顧客判断":
                problems.append(f"課題 {key} 顧客判断 未照会。この会話で質問する。{customer_question(row)}")
            elif state in {"未照会", "確認待ち"}:
                problems.append(f"課題 {key} {row.get('判断区分', '')} {state}。"
                                f"決定責任者 {row.get('決定責任者') or '未記入'} の判断結果を確認する")
            elif state == "対応待ち":
                problems.append(f"課題 {key} 対応待ち。記録済みの決定を反映先に適用して証跡を確認する")
            elif state == "完了":
                if key not in self.verified:
                    self.verified[key] = completion_problems(self.root, row, decision_event=self.decision_events.get(key))
                problems.extend(self.verified[key])
            else:
                problems.append(f"課題 {key} の状態を確認する。{state}")
        return versions, problems

    def check_screen(self, tickets: set[str]) -> tuple[dict[str, str], list[str]]:
        versions = {}
        problems = []
        fields = ("確認先", "回答・決定日", "回答・決定内容", "判断根拠・参照先")
        for key in sorted(tickets):
            row = self.by_id.get(key)
            if row is None:
                versions[key] = ""
                problems.append(f"画面試作に対応する課題 {key} を課題管理表で特定できない")
                continue
            versions[key] = self.version(row, ("状態", *fields))
            if row.get("状態") not in {"対応待ち", "完了"} or any(
                cell_error(row.get(field, ""), required=True) for field in fields
            ):
                problems.append(f"画面試作の課題 {key} に利用者の回答・決定と根拠を記録する")
        return versions, problems

    def recorded_problems(self, phase: str, gate: Gate, obligations=()) -> list[str]:
        at_finish = gate.status in {"通過", "保留"} and not gate.restart_required
        current, problems = self.check(phase, gate, finish=at_finish, obligations=obligations)
        if gate.status == "通過":
            problems.extend(changed_decisions(gate.finish_decisions, current, "finish"))
        elif not gate.restart_required:
            entry = self.check(phase, gate, finish=False)[0] if at_finish else current
            problems.extend(changed_decisions(gate.entry_decisions, entry, "start"))
        if phase == "requirements-definition" and at_finish:
            if gate.status == "通過" and gate.exclusion_decisions:
                current_exclusions = self.exclusion_versions(set(gate.exclusion_decisions))
                problems.extend(changed_decisions(gate.exclusion_decisions, current_exclusions, "finish"))
            try:
                # Older gates recorded the requirements document but no per-ticket snapshot.
                tickets = (set(gate.screen_decisions) if gate.screen_decisions is not None else
                           legacy_screen_tickets(self.root, gate.documents))
            except (OSError, ValueError) as error:
                problems.append(f"画面試作の課題 ID を確認できない。{error}")
            else:
                screens, missing = self.check_screen(tickets)
                problems.extend(missing)
                if gate.status == "通過" and gate.screen_decisions is not None:
                    problems.extend(changed_decisions(gate.screen_decisions, screens, "finish"))
        return problems


def load_gates(conn: sqlite3.Connection, work_id: str) -> dict[str, Gate]:
    try:
        rows = conn.execute("SELECT phase, value FROM phase_gates WHERE work_id = ?", (work_id,))
    except sqlite3.OperationalError:
        # A project's first issue can create the shared database before the first phase starts.
        objects = conn.execute("SELECT COUNT(*) FROM sqlite_master WHERE type IN ('table','view') "
                               "AND name NOT GLOB 'sqlite_*'").fetchone()[0]
        if objects == 1 and has_revisions(conn):
            return {}
        raise
    gates = {}
    for phase, value in rows:
        data = json.loads(value)
        if "legacy_tests" not in data and phase in TEST_PHASES:
            data["legacy_tests"] = bool(data.get("documents")) or data.get("status") == "通過"
        gates[phase] = Gate(**data)
    return gates


def changed_defect_decisions(root: Path, checks: dict) -> list[str]:
    if not checks:
        return []
    problems = []
    try:
        with closing(sqlite3.connect((root / DATABASE).resolve().as_uri() + "?mode=ro", uri=True)) as conn:
            conn.execute("BEGIN")
            for key, saved in checks.items():
                for number, revision in saved["events"].items():
                    changes = conn.execute("SELECT id,data FROM test_defect_events WHERE run=? AND id>=? ORDER BY id",
                                           (int(number), revision))
                    original = changes.fetchone()
                    if (not original or original[0] != revision or
                            any(json.loads(row[1])["action"] in {"reopen", "handoff", "duplicate"} for row in changes)):
                        problems.append(f"{key} の処置・引継ぎが更新された。finish で再確認する")
                        break
                for number, count in saved["reviews"].items():
                    current = conn.execute("SELECT COUNT(*) FROM test_reviews WHERE run=?", (int(number),)).fetchone()[0]
                    if current != count:
                        problems.append(f"{key} の確認 RUN-{int(number):06d} が再判定された。finish で再確認する")
    except (OSError, sqlite3.Error, ValueError, KeyError) as error:
        problems.append(f"不具合管理表の工程判定根拠を照合できない。{error}")
    return problems


def required_decisions(root, phase, gate, gates, decisions, inputs, documents, *, point, evidence=(), unresolved=None):
    """Select only this work's inputs, passed upstream documents and submitted artifacts."""
    sources = dict.fromkeys([*gate.obligation_inputs, *inputs], "")
    # A named input is authoritative regardless of its directory. Test payloads supplied only
    # as execution evidence are observations, not new project decisions.
    retained = []
    for earlier in gate.scope[:gate.scope.index(phase)]:
        prior = gates.get(earlier)
        if prior and prior.status == "通過":
            for path in prior.inputs:
                sources.setdefault(path, "")
            sources.update(dict.fromkeys(prior.documents, earlier))
            retained.extend(prior.obligations)
    supplemental_text = set()
    for name in evidence:
        path = Path(name)
        if name in sources or name in documents or any(part.casefold() in {"fixtures", "testdata", "test-evidence", "logs"}
                                                        for part in path.parts):
            continue
        if path.suffix.casefold() in {".txt", ".text", ".rst"}:
            supplemental_text.add(name)
        else:
            sources[name] = ""
    references, missing = phase_obligations.referenced_inputs(root, [*sources, *documents])
    for path in references:
        sources.setdefault(path, "")
    supplemental_text.difference_update(sources)
    sources.update(dict.fromkeys(supplemental_text, ""))
    due, problems, declarations = phase_obligations.review(
        root, phase, gate.mode, decisions.work_id, sources, documents, decisions.by_id,
        scope=gate.scope, retained=[*retained, *gate.obligations], point=point, unresolved=unresolved,
        incidental_text=supplemental_text)
    return due, [*missing, *problems], declarations, references


def review_problems(root: Path, phase: str, gate: Gate, decisions: IssueDecisions, gates: dict[str, Gate],
                    *, unresolved=None) -> list[str]:
    import change_control
    reviewing = gate.status in {"通過", "保留"} and not gate.restart_required
    decision_sources = gate.decision_review_sources
    if decision_sources is None:
        # Older change records combine release artifacts and manually supplied evidence.
        decision_sources = [] if gate.change_plan is not None else gate.evidence
    due, problems, _, _ = required_decisions(root, phase, gate, gates, decisions, gate.inputs,
                                             gate.documents if reviewing else (), point="finish" if reviewing else "start",
                                             evidence=decision_sources if reviewing else (), unresolved=unresolved)
    problems.extend(decisions.recorded_problems(phase, gate, due))
    problems.extend(change_control.snapshot_problems(root, decisions.work_id, phase, gate, change_control.registered(gates)))
    problems.extend(readiness.snapshot_problems(root, decisions.work_id, phase, gate))
    problems.extend(changed_defect_decisions(root, gate.defect_checks))
    problems.extend(changed_files(root, gate.inputs, gate.obligation_evidence, gate.design_inputs or {}, gate.documents,
                                  gate.evidence))
    if phase == "release" and gate.status == "通過" and not gate.publication:
        problems.append("旧記録の工程判定は通過。現在のリリース書で finish を実行し、公開可否を再確認する")
    return problems


def inspect_work(root: Path, work_id: str, current: list[dict], history: list[dict], *,
                 unresolved=None) -> tuple[tuple[str, str] | None, set[str]]:
    """Return the earliest unfinished gate and the linked issues, with no writes or external tools."""
    path = root / DATABASE
    if not path.is_file():
        return None, set()
    try:
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as conn:
            gates = load_gates(conn, work_id)
        if not gates:
            return None, set()
        scope = next(iter(gates.values())).scope
        if (not isinstance(scope, list) or not scope or len(set(scope)) != len(scope)
                or any(phase not in PHASES for phase in scope)
                or any(phase not in scope or gate.scope != scope or gate.status not in {"通過", "保留", "作業中"}
                       for phase, gate in gates.items())):
            raise ValueError("作業範囲または判定が不正")
        decisions = IssueDecisions.from_rows(root, work_id, current, history)
        linked = {key for gate in gates.values() for key in (*gate.linked_issues, *(gate.screen_decisions or {}))}
        for phase, gate in gates.items():
            linked.update(key for key in gate.document_issues if decisions.by_id.get(key, {}).get("判定工程") == phase)
        for phase in scope:
            gate = gates.get(phase)
            if gate is None:
                return (phase, "未着手"), linked
            problems = review_problems(root, phase, gate, decisions, gates, unresolved=unresolved)
            if gate.restart_required or problems:
                return (phase, "保留"), linked
            if gate.status != "通過":
                return (phase, gate.status), linked
            if phase in TEST_PHASES and gate.target_checks is None:
                # Only the phase CLI can rebuild missing legacy Markdown target checks.
                return (phase, "保留"), linked
        return None, linked
    except (sqlite3.Error, OSError, TypeError, KeyError, AttributeError, ValueError) as error:
        raise ValueError(f"工程台帳の作業範囲と判定記録を読み取れなかった。{error}") from error
