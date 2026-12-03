# /// script
# requires-python = ">=3.10"
# dependencies = ["markdown-it-py==4.0.0", "openpyxl==3.1.5", "pillow>=10.4,<14"]
# ///
"""Check and record RDC phase entry and completion decisions."""

import argparse
import json
import re
import sqlite3
import sys
from contextlib import closing
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from markdown_it.tree import SyntaxTreeNode

sys.dont_write_bytecode = True
from check_document import (
    SCREEN_REVIEW, TEST_OUTCOMES, cell_error, check_design_artifacts, check_requirement_decisions, digest,
    inspect_document, issue_references,
    item_id, read_sections, release_publication, section_rows, visible_text,
)
import design_files
from gate_snapshot import (
    DATABASE, ROW_EVIDENCE, Gate, IssueDecisions, changed_decisions, changed_files, load_gates,
    required_decisions, review_problems, same_file_versions,
)
from issue_log import ISSUE_ID, LEDGER
from rdc_dates import display_datetime
from target_trace import MARKDOWN_FILES, match_targets
import readiness
import test_history as journal
import acceptance
import test_preparation as preparation
import defect_tracking as defects
import change_control


PHASE_ORDERS = {
    "production": (
        "investigation", "requirements-definition", "basic-design", "detailed-design",
        "implementation", "unit-testing", "integration-testing", "system-testing", "release",
    ),
    "poc": ("requirements-definition", "implementation", "system-testing"),
    "independent": ("investigation", "release"),
}


@dataclass(frozen=True)
class TestSource:
    phase: str
    heading: str
    id_column: str
    case_column: str


TEST_SOURCES = {
    "unit-testing": TestSource(
        "detailed-design", "部品仕様（必須）", "仕様 ID・項目名",
        "詳細設計の仕様 ID・項目名",
    ),
    "integration-testing": TestSource(
        "basic-design", "要素間の契約（補足）", "契約 ID・項目名",
        "基本設計の契約 ID・項目名",
    ),
    "system-testing": TestSource(
        "requirements-definition", "受け入れ条件（本番必須）", "条件 ID・項目名",
        "要件定義の条件 ID・項目名",
    ),
}
CASE_COLUMN = "ケース ID・項目名"
@dataclass(frozen=True)
class Decision:
    status: str
    details: list[str] = field(default_factory=list)
    note: str = ""


def fingerprint(root: Path, paths: list[Path]) -> dict[str, str]:
    files = {}
    for raw in paths:
        path = (root / raw).resolve(strict=True)
        name = path.relative_to(root).as_posix() if path.is_relative_to(root) else str(path)
        files[name] = digest(path)
    return files


def screen_tickets(documents: list[dict[str, list[SyntaxTreeNode]]]) -> set[str]:
    return {
        item_id(row["課題 ID"])
        for document in documents for row in section_rows(document, SCREEN_REVIEW)
        if row.get("課題 ID")
    }


def save_gate(conn: sqlite3.Connection, work_id: str, phase: str, gate: Gate) -> None:
    gate.updated = datetime.now(timezone.utc).isoformat(timespec="seconds")
    conn.execute(
        "INSERT INTO phase_gates (work_id, phase, value) VALUES (?, ?, ?) "
        "ON CONFLICT (work_id, phase) DO UPDATE SET value = excluded.value",
        (work_id, phase, json.dumps(asdict(gate), ensure_ascii=False)),
    )


def previous_issues(
    root: Path, gates: dict[str, Gate], scope: list[str], phase: str, decisions: IssueDecisions,
) -> list[str]:
    issues = []
    for previous in scope[:scope.index(phase)]:
        gate = gates.get(previous)
        if gate is None:
            issues.append(f"{previous} のゲートが通過していない")
            continue
        problems = review_problems(root, previous, gate, decisions, gates)
        if gate.status != "通過":
            issues.append(f"{previous} のゲートが通過していない")
            problems.extend(gate.issues)
        else:
            _, target_problems = stored_target_checks(root, gates, previous)
            problems.extend(target_problems)
        issues.extend(f"{previous} — {problem}" for problem in dict.fromkeys(problems))
    return issues


def invalidate_following(
    conn: sqlite3.Connection, work_id: str, gates: dict[str, Gate], scope: list[str], phase: str
) -> None:
    for later in scope[scope.index(phase) + 1:]:
        if later in gates:
            gate = gates[later]
            gate.status = "保留"
            gate.restart_required = True
            gate.issues = [f"{phase} の判定が更新された。入力を確認して start を実行する"]
            save_gate(conn, work_id, later, gate)


def verify_targets(
    phase: str, mode: str, targets: list[str], root: Path, sources: dict[str, str], map_name: str = "",
) -> tuple[dict[str, str], list[str]]:
    rule = TEST_SOURCES[phase]
    heading = rule.heading
    if phase == "system-testing" and mode == "poc":
        heading = "仮説と成功条件（試作必須）"
    return match_targets(root, targets, sources, heading, rule.id_column, map_name)


def upstream_documents(gates: dict[str, Gate], phase: str) -> dict[str, str]:
    upstream = gates.get(TEST_SOURCES[phase].phase)
    return upstream.documents if upstream else {}


def linked_design_inputs(root: Path, phase: str, documents: dict[str, str]) -> dict[str, str]:
    headings = {"unit-testing": (design_files.FUNCTIONS, design_files.DATABASE),
                "integration-testing": (design_files.BASIC,)}.get(phase)
    versions = {}
    if not headings:
        return versions
    for name in documents:
        source = root / name
        if source.suffix.lower() not in MARKDOWN_FILES:
            continue
        sections = read_sections(source)
        if not any(title in sections for title in headings):
            continue
        problems, assets = check_design_artifacts(TEST_SOURCES[phase].phase, source, sections)
        if problems:
            raise ValueError(f"{name} — " + "、".join(problems))
        for path, version in assets.items():
            key = path.relative_to(root).as_posix() if path.is_relative_to(root) else str(path)
            if key in versions and versions[key] != version:
                raise ValueError(f"設計資料の版が照合中に変わった。{key}")
            versions[key] = version
    return versions


def trial_sources(gates: dict[str, Gate], phase: str) -> dict[str, str]:
    gate = gates[phase]
    return {**gate.inputs, **upstream_documents(gates, phase), **(gate.design_inputs or {})}


def stored_target_checks(
    root: Path, gates: dict[str, Gate], phase: str
) -> tuple[dict[str, str], list[str]]:
    gate = gates[phase]
    if phase not in TEST_SOURCES:
        return {}, []
    if gate.design_inputs is None:
        try:
            if linked_design_inputs(root, phase, {**gate.inputs, **upstream_documents(gates, phase)}):
                return {}, ["設計図・DB設計付表の試行版が未登録。start で確認する"]
        except (OSError, ValueError) as error:
            return {}, [f"設計図・DB設計付表を start で再確認する。{error}"]
    if gate.target_checks is not None:
        return gate.target_checks, []
    sources = {**gate.inputs, **upstream_documents(gates, phase)}
    try:
        if gate.targets and sources:
            checked, problems = verify_targets(phase, gate.mode, gate.targets, root, sources)
            if not problems:
                return checked, []
        else:
            problems = ["対象 ID または元資料の記録がない"]
    except (OSError, ValueError) as error:
        problems = [str(error)]
    return {}, [f"旧記録の工程判定 {gate.status}。対象 ID を start で再照合する", *problems]


def publication_details(gate: Gate, *, stale: bool = False) -> list[str]:
    review = {"confirmed": "確認済み", "pending": "確認待ち"}.get(gate.release_review, "未記録")
    decision = gate.publication or "保留"
    if stale:
        review, decision = "再確認待ち", "保留"
    elif decision == "公開可" and (gate.status != "通過" or gate.release_review != "confirmed"):
        decision = "保留"
    return [f"工程レビュー {review}", f"公開可否 {decision}"]


def test_issues(
    phase: str, targets: list[str], documents: list[dict[str, list[SyntaxTreeNode]]], finals: dict,
    *, source_items=None, root=None,
) -> list[str]:
    target_column = TEST_SOURCES[phase].case_column
    cases: dict[str, str] = {}
    case_fields = {}
    runs: dict[str, str] = {}
    completed: set[str] = set()
    judged: set[str] = set()
    issues = []
    for sections in documents:
        for row in section_rows(sections, "試験ケース（必須）"):
            case = item_id(row[CASE_COLUMN])
            if case in cases:
                issues.append(f"試験ケース ID が重複している。{case}")
            cases[case] = item_id(row[target_column])
            case_fields[case] = row

    for sections in documents:
        for row in section_rows(sections, "実行結果（必須）"):
            run = item_id(row["実行 ID"])
            case = item_id(row[CASE_COLUMN])
            if run in runs:
                issues.append(f"実行 ID が重複している。{run}")
            runs[run] = case
            if case not in cases:
                issues.append(f"実行結果 {run} に対応する試験ケースがない。{case}")
            elif row["判定"].strip("`").strip() not in TEST_OUTCOMES:
                issues.append(f"実行結果 {run} の当初判定を確認する")
            elif case in finals and finals[case].name == run and finals[case].final in TEST_OUTCOMES[:2]:
                completed.add(case)

    if phase == "system-testing":
        title, column, links = (
            "対象範囲の判定（必須）",
            "条件 ID・項目名",
            "対応するケース・実行 ID",
        )
        verdict = "判定"
        criteria = acceptance.criteria_for(source_items or {}, documents)
        scopes = acceptance.scope_rows(case_fields, finals, criteria, root)
    else:
        title, column, links = (
            "試験範囲と完了判定（必須）",
            "判定根拠の項目 ID",
            "対応ケース・実行 ID",
        )
        verdict = "対象範囲の判定"
    failed_targets = {
        target
        for case, target in cases.items()
        if case in finals and finals[case].final == "不合格"
    }
    for sections in documents:
        for row in section_rows(sections, title):
            key = item_id(row[column])
            if key in failed_targets and re.match(
                r"^(?:全件)?合格(?:$|[\s（(:：。])", row[verdict].strip("` ")
            ):
                issues.append(f"{key} の最終不合格ケースと対象範囲の合格判定が一致しない")
            references = set(re.split(r"[`\s,、/／]+", row[links]))
            if phase == acceptance.PHASE and key in scopes:
                expected = scopes[key]
                decision = visible_text(row[verdict]).strip().removeprefix("全件")
                if decision != expected[2] or expected[2] in ("判定不能", "実施不能"):
                    issues.append(f"{key} の条件全体の判定は {expected[2]}。未確認の範囲 {expected[4]}。"
                                  "原証跡を照合し、不足は同じケース ID で再試験する")
                required_refs = set(re.split(r"[\s、/]+", expected[1]))
                if not required_refs <= references:
                    issues.append(f"{key} の対象範囲に、観測に対応するケース・実行 ID を記録する。{expected[1]}")
                for index in (3, 4):
                    # Keep the generated observations visible; the remaining-impact cell may add context.
                    value = visible_text(row[acceptance.COLUMNS[index]])
                    lines = [visible_text(line) for line in expected[index].splitlines()]
                    if index == 3:
                        matches = value.splitlines() == lines
                    else:
                        matches = expected[4].startswith("該当なし（") or all(line in value for line in lines)
                    if not matches:
                        issues.append(f"{key} の「{acceptance.COLUMNS[index]}」を test-report と照合する。{expected[index]}")
            matching_runs = (
                runs[run]
                for run in references & runs.keys()
                if runs[run] in completed and finals[runs[run]].name == run
            )
            if any(case in references and cases.get(case) == key for case in matching_runs):
                judged.add(key)

    for key in targets:
        matching = [case for case, target in cases.items() if target == key]
        if not matching:
            issues.append(f"対象 ID {key} の試験ケースがない")
            continue
        for case in matching:
            if case not in completed:
                issues.append(f"対象 ID {key} のケース {case} に合否を判定した実行結果がない")
        if key not in judged:
            issues.append(f"対象 ID {key} の完了判定に対応するケース・実行 ID がない")
    return issues


def start_phase(
    args: argparse.Namespace, root: Path, conn: sqlite3.Connection, gates: dict[str, Gate]
) -> Decision:
    scope = [phase.strip() for phase in args.scope.split(",")]
    order = PHASE_ORDERS[args.mode]
    if scope != [phase for phase in order if phase in scope] or args.phase not in scope:
        raise ValueError("指定の開発区分の工程順で、着手する工程を含む作業範囲を指定する")
    if args.mode == "independent" and len(scope) != 1:
        raise ValueError("開発区分が適用外の場合は調査またはリリースを１工程指定する")
    if gates and any(gate.mode != args.mode or gate.scope != scope for gate in gates.values()):
        raise ValueError("作業 ID に登録済みの開発区分・作業範囲と一致しない")

    targets = sorted(set(args.target_id))
    current = gates.get(args.phase)
    if current and current.targets and current.targets != targets:
        raise ValueError("着手時に登録した対象 ID と一致しない。対象を変更する場合は新しい作業 ID を使う")
    if any(key != item_id(key) or cell_error(key, required=True) for key in targets):
        raise ValueError("--target-id には試験対象の ID を個別に指定する")
    if args.target_map and args.phase not in TEST_SOURCES:
        raise ValueError("--target-map は試験工程の対象 ID の照合に指定する")

    gate = current or Gate(args.mode, scope, [], {})
    problems = []
    plan = change_control.registered(gates)
    default = change_control.default_record(args.work_id)
    declared = args.change_record or args.post_release or (default and (root / default).is_file())
    if not plan and not declared and args.mode != "poc" and set(scope) != {"investigation"}:
        declared = change_control.distributed_input(root, conn, args.work_id, args.input_evidence)
    if plan is not None or declared:
        previous_plan = plan.copy() if plan else None
        try:
            if plan is None:
                gate.change_plan = plan = {"record": default.as_posix() if default else ""}
            if args.change_record:
                name = change_control.project_name(root, args.change_record)
                if "version" in plan and name != plan["record"]:
                    raise ValueError(f"作業 ID に登録された変更記録を使用する。{plan['record']}")
                plan["record"] = name
            if not plan["record"]:
                raise ValueError("この作業 ID の変更記録を --change-record で指定する。")
            change_control.register(root, args.work_id, plan)
        except (OSError, ValueError) as error:
            problems.append(f"リリース後の変更 — {error}")
        if previous_plan != plan:
            for saved_phase, saved_gate in gates.items():
                if saved_gate is not gate and saved_gate.change_plan is plan:
                    save_gate(conn, args.work_id, saved_phase, saved_gate)
    try:
        return enter_with_inputs(args, root, conn, gates, gate, targets, problems)
    except (OSError, ValueError) as error:
        if plan is None:
            raise
        # A missing trial input must not roll back an explicitly registered change or its original versions.
        gate.status, gate.restart_required, gate.issues = "保留", True, [str(error)]
        save_gate(conn, args.work_id, args.phase, gate)
        invalidate_following(conn, args.work_id, gates, scope, args.phase)
        return Decision("保留", gate.issues)


def enter_with_inputs(args, root, conn, gates, gate, targets, problems):
    scope = gate.scope
    current = gates.get(args.phase)
    decisions = IssueDecisions.read(root, args.work_id)
    gate.linked_issues = sorted(set(gate.linked_issues).union(args.issue_id))
    decisions.remember_deadlines(args.phase, gate)
    for key in decisions.scoped_ids(args.phase):
        if decisions.by_id[key]["判定時点"] == "完了前":
            gate.finish_decisions.setdefault(key, "")
    input_names = []
    for path in args.input_evidence:
        path = (root / path).resolve()
        input_names.append(path.relative_to(root).as_posix() if path.is_relative_to(root) else str(path))
    due, findings, gate.obligations, gate.obligation_evidence = required_decisions(
        root, args.phase, gate, gates, decisions, input_names, (), point="start")
    # Keep the original sources of decisions even if a repeated start omits --input-evidence.
    discovered = {item["source"] for item in gate.obligations}
    source_paths = set(input_names) | gate.obligation_evidence.keys()
    gate.obligation_inputs = sorted(set(gate.obligation_inputs) | (discovered & source_paths))
    for name in gate.obligation_inputs:
        try:
            gate.obligation_evidence[name] = digest(root / name)
        except OSError as error:
            findings.append(f"判定期限を登録した原資料を確認する。{name} — {error}")
    problems.extend(findings)
    entry, decision_problems = decisions.check(args.phase, gate, finish=False, obligations=due)
    problems.extend(decision_problems)
    if args.no_external:
        readiness.register(conn, root, args.work_id)
    resources = readiness.Review.read(root, args.work_id, conn)
    external = resources.assess(args.phase, "start")
    if resources.record or args.phase in readiness.REVIEWED_PHASES:
        gate.external_entry = external.versions
    problems.extend(external.problems)
    problems.extend(previous_issues(root, gates, scope, args.phase, decisions))
    if problems:
        gate.entry_decisions = entry
        gate.status, gate.restart_required, gate.issues = "保留", True, []
        # Status rechecks the current sources and ledger. A resolved question must not
        # reappear as unasked just because it blocked the previous start attempt.
        for name in input_names:
            try:
                gate.inputs[name] = digest(root / name)
            except OSError:
                gate.issues.append(f"着手時に確認できなかった入力資料 {name} を指定して start を再実行する")
        save_gate(conn, args.work_id, args.phase, gate)
        invalidate_following(conn, args.work_id, gates, scope, args.phase)
        return Decision("保留", problems)

    inputs: dict[str, str] = {}
    design_inputs = None
    checks = None
    if args.phase in TEST_SOURCES:
        if not targets:
            raise ValueError("試験の着手前に、対象となる仕様・契約・条件の ID を指定する")
        test_plan = journal.plans_for(conn, args.work_id).get(args.phase)
        if test_plan:
            target_column = TEST_SOURCES[args.phase].case_column
            planned = {item_id(case["fields"][target_column]) for case in test_plan["cases"].values()}
            if set(targets) != planned:
                raise ValueError("対象 ID が登録済みの初回計画と一致しない")
        source_documents = upstream_documents(gates, args.phase)
        try:
            inputs = fingerprint(root, args.input_evidence)
            originals = {**inputs, **source_documents}
            map_name = ""
            if args.target_map:
                mapping = fingerprint(root, [args.target_map])
                map_name = next(iter(mapping))
                originals.pop(map_name, None)
                inputs.update(mapping)
            if not originals:
                raise ValueError("対象 ID の根拠となる上流資料を --input-evidence で指定する")
            checks, problems = verify_targets(args.phase, args.mode, targets, root, originals, map_name)
            design_inputs = linked_design_inputs(root, args.phase, originals)
            problems.extend(changed_files(root, source_documents, inputs, design_inputs))
        except (OSError, ValueError) as error:
            problems = [f"対象 ID の照合待ち（{', '.join(targets)}）。{error}"]
        if problems:
            # A rejected first request must not lock a typo as the work item's target.
            gate.inputs, gate.target_checks = inputs, checks or {}
            gate.entry_decisions = entry
            gate.status, gate.restart_required, gate.issues = "保留", True, problems
            save_gate(conn, args.work_id, args.phase, gate)
            invalidate_following(conn, args.work_id, gates, scope, args.phase)
            return Decision("保留", problems)
    else:
        inputs = fingerprint(root, args.input_evidence)

    gate = Gate(args.mode, scope, targets, inputs, legacy_tests=bool(current and current.legacy_tests),
                target_checks=checks, linked_issues=gate.linked_issues,
                document_issues=gate.document_issues, entry_decisions=entry, finish_decisions=gate.finish_decisions,
                design_inputs=design_inputs, change_plan=gate.change_plan, obligations=gate.obligations,
                obligation_inputs=gate.obligation_inputs, obligation_evidence=gate.obligation_evidence,
                decision_deadlines=gate.decision_deadlines)
    gate.external_entry = external.versions if resources.record or args.phase in readiness.REVIEWED_PHASES else None
    save_gate(conn, args.work_id, args.phase, gate)
    invalidate_following(conn, args.work_id, gates, scope, args.phase)
    details = [f"対象 ID {', '.join(targets)}"] if targets else []
    details.extend(f"{key} — {result}" for key, result in (checks or {}).items())
    if entry:
        details.append(f"着手前に確認した課題 ID {', '.join(sorted(entry))}")
    details.extend(resources.summary(args.phase))
    plan = gate.change_plan or change_control.registered(gates)
    if plan:
        details.append(f"リリース後の変更 {plan['record']} — 現行リリース版 {plan['version']}")
    return Decision("着手可", details)


def finish_phase(
    args: argparse.Namespace, root: Path, conn: sqlite3.Connection, gates: dict[str, Gate]
) -> Decision:
    gate = gates.get(args.phase)
    if gate is None or gate.restart_required:
        raise ValueError(f"{args.phase} の着手を start で確認する")

    decisions = IssueDecisions.read(root, args.work_id)
    gate.linked_issues = sorted(set(gate.linked_issues).union(args.issue_id))
    decisions.remember_deadlines(args.phase, gate)
    issues = []
    documents: dict[str, str] = {}
    evidence: dict[str, str] = {}
    plan = change_control.registered(gates)
    change_review = None
    verified = {}
    if plan is not None:
        try:
            change_review, verified, problems = change_control.review(root, args.work_id, args.phase, gate.scope, plan)
            evidence.update(verified)
            issues.extend(problems)
        except (OSError, ValueError) as error:
            issues.append(f"リリース後の変更 — {error}")
    elif (default := change_control.default_record(args.work_id)) and (root / default).is_file():
        issues.append(f"変更前の版を start で登録する。{default}")
    if not args.document:
        issues.append("工程文書が指定されていない")
    if not args.evidence:
        issues.append("完了条件の証跡が指定されていない")
    if args.review != "confirmed":
        issues.append("工程 Skill の完了条件の確認が完了していない")
    resources = readiness.Review.read(root, args.work_id, conn)
    external = resources.assess(args.phase, "finish")
    issues.extend(external.problems)
    issues.extend(resources.entry_changes(args.phase, gate.external_entry))
    submitted_evidence: dict[str, str] = {}
    for paths, fingerprints in ((args.document, documents), (args.evidence, submitted_evidence)):
        for path in paths:
            try:
                fingerprints.update(fingerprint(root, [path]))
            except (OSError, ValueError) as error:
                issues.append(f"資料を読み取れない。{path} — {error}")
    evidence.update(submitted_evidence)

    sections = []
    inspected = []
    publication_decisions = []
    for name in documents:
        try:
            inspection = inspect_document(args.phase, root / name, gate.mode)
            for path, version in inspection.design_evidence.items():
                asset = path.relative_to(root).as_posix() if path.is_relative_to(root) else str(path)
                if asset in evidence and evidence[asset] != version:
                    issues.append(f"設計資料の版が照合中に変わった。{asset}")
                evidence[asset] = version
            inspected.append(inspection.sections)
            issues.extend(f"{name} — {problem}" for problem in inspection.blocking)
            if args.phase == "release":
                decision, blockers = release_publication(inspection.sections)
                publication_decisions.append(decision)
                issues.extend(f"{name} — {problem}" for problem in blockers)
            if not inspection.blocking:
                sections.append(inspection.sections)
        except (OSError, ValueError) as error:
            issues.append(f"{name} — {error}")
    prior_references = gate.document_issues
    gate.external_refs = sorted(readiness.references(
        visible_text(value) for document in inspected for section in readiness.REFERENCE_SECTIONS.get(args.phase, ())
        for row in section_rows(document, section, all_tables=True) for value in row.values()
    ))
    issues.extend(resources.reference_problems(gate.external_refs))
    due, findings, obligations, references = required_decisions(
        root, args.phase, gate, gates, decisions, gate.inputs, documents, point="finish", evidence=submitted_evidence)
    gate.document_issues = sorted(issue_references(args.phase, inspected) | due)
    decision_versions, decision_issues = decisions.check(args.phase, gate, finish=True, obligations=due)
    decision_issues.extend(findings)
    for name, version in references.items():
        if name in evidence and evidence[name] != version:
            issues.append(f"照合中に工程判断の原資料が変更された。{name}")
        evidence[name] = version
    entry, entry_problems = decisions.check(args.phase, gate, finish=False)
    decision_issues.extend(entry_problems)
    decision_issues.extend(changed_decisions(gate.entry_decisions, entry, "start"))
    screens = {}
    exclusions = {}
    if args.phase == "requirements-definition":
        exclusion_tickets = set()
        for document in inspected:
            tickets, problems = check_requirement_decisions(document, decisions.by_id)
            exclusion_tickets.update(tickets)
            issues.extend(problems)
        exclusions = decisions.exclusion_versions(exclusion_tickets)
        screens, screen_problems = decisions.check_screen(screen_tickets(sections))
        decision_issues.extend(screen_problems)
    if LEDGER.as_posix() in evidence and (decision_versions or screens or exclusions or gate.document_issues):
        evidence[LEDGER.as_posix()] = ROW_EVIDENCE
    counts = []
    defect_checks = {}
    if args.phase in TEST_SOURCES:
        plan = journal.plans_for(conn, args.work_id).get(args.phase)
        attempts = journal.attempts_for(conn, args.work_id) if plan else {}
        issues.extend(journal.completion_issues(root, args.phase, plan, attempts, sections))
        issues.extend(defects.completion_issues(conn, root, args.work_id, args.phase, defect_checks, evidence))
        finals = {case: runs[-1] for (phase, case), runs in attempts.items() if phase == args.phase}
        issues.extend(resources.unplanned(args.phase, plan["cases"] if plan else {}))
        recorded_cases = [(case, entry["fields"]) for case, entry in (plan or {}).get("cases", {}).items()]
        current_cases = [(item_id(row[CASE_COLUMN]), row) for document in inspected
                         for row in section_rows(document, journal.CASE_SECTION) if CASE_COLUMN in row]
        for case, fields in recorded_cases + current_cases:
            issues.extend(journal.external_case_problems(resources, args.phase, case, fields))
        for run in finals.values():
            if run.final in TEST_OUTCOMES[:2]:
                issues.extend(resources.trial_changes(args.phase, run))
        source_versions = trial_sources(gates, args.phase)
        criteria = {}
        if args.phase == acceptance.PHASE:
            try:
                criteria = acceptance.source_items(root, source_versions, gate.mode)
            except (OSError, ValueError) as error:
                issues.append(f"受け入れ条件・成功条件の原本を照合できない。{error}")
        issues.extend(test_issues(args.phase, gate.targets, sections, finals, source_items=criteria, root=root))
        for case, run in finals.items():
            if run.final not in TEST_OUTCOMES[:2]:
                continue
            recorded = run.start["baseline"]
            # Older attempts can prove the same sources through an explicit baseline.
            names = run.start.get("target_inputs", source_versions)
            if not same_file_versions(root, {name: recorded.get(name) for name in names}, source_versions):
                issues.append(f"{case} — 最終試行の対象資料と現在の照合版が異なる。同じケース ID で再試験する")
        if plan:
            counts = journal.count_lines(((args.phase, key) for key in plan["cases"]), attempts)
            for (phase, _), runs in attempts.items():
                if phase == args.phase:
                    evidence.update(
                        {run.result["log"]: run.result["hash"] for run in runs if run.result}
                    )

    decision_issues.extend(previous_issues(root, gates, gate.scope, args.phase, decisions))
    _, target_problems = stored_target_checks(root, gates, args.phase)
    issues.extend(target_problems)
    issues.extend(changed_files(root, gate.inputs, gate.obligation_evidence, gate.design_inputs or {}, documents,
                                evidence, verified))
    if args.phase == "release":
        gate.release_review = args.review
        if "公開不可" in publication_decisions:
            gate.publication = "公開不可"
        elif publication_decisions and all(v == "公開可" for v in publication_decisions):
            gate.publication = "公開可"
        else:
            gate.publication = "保留"
        if gate.publication != "公開可" and not issues:
            issues.append("公開可否を確認する")
    status = "保留" if issues or decision_issues else "通過"
    external_finish = external.versions if resources.record or args.phase in readiness.REVIEWED_PHASES else None
    if (gate.status != status or not same_file_versions(root, gate.documents, documents)
            or not same_file_versions(root, gate.evidence, evidence)
            or gate.finish_decisions != decision_versions or (gate.screen_decisions or {}) != screens
            or gate.exclusion_decisions != exclusions
            or gate.document_issues != prior_references or gate.external_finish != external_finish
            or gate.defect_checks != defect_checks or gate.change_review != change_review or gate.obligations != obligations):
        invalidate_following(conn, args.work_id, gates, gate.scope, args.phase)
    gate.external_finish = external_finish
    gate.defect_checks = defect_checks
    gate.change_review = change_review
    gate.obligations = obligations
    gate.status = status
    gate.documents = documents
    gate.evidence = evidence
    gate.decision_review_sources = sorted(submitted_evidence)
    gate.finish_decisions = decision_versions
    gate.screen_decisions = screens
    gate.exclusion_decisions = exclusions
    gate.note = args.note
    gate.issues = issues
    save_gate(conn, args.work_id, args.phase, gate)
    details = publication_details(gate) if args.phase == "release" else []
    details.extend(change_control.summary(change_review))
    if status == "通過" and decision_versions:
        details.append(f"反映を確認した課題 ID {', '.join(sorted(decision_versions))}")
    return Decision(status, details + issues + list(dict.fromkeys(decision_issues)) + counts, gate.note)


def print_report(title: str, issues: list[str], note: str = "") -> None:
    print(title)
    for issue in issues:
        print(f"- {issue}")
    if note:
        print(f"  {note}")


def show_status(root: Path, work_id: str, gates: dict[str, Gate], plans: dict, attempts: dict) -> int:
    resources = readiness.Review.read(root, work_id)
    if not gates:
        print("判定記録がない")
        if resources.record:
            print(f"外部準備の確認者 {resources.record['reviewer']}")
            phases = {entry["row"]["phase"] for entry in resources.record["resources"].values()}
            for phase in sorted(phases):
                print_report(phase, resources.summary(phase))
        return 0
    scope = next(iter(gates.values())).scope
    decisions = IssueDecisions.read(root, work_id)
    for phase in scope:
        gate = gates.get(phase)
        counts = (
            journal.count_lines(((phase, key) for key in plans[phase]["cases"]), attempts)
            if phase in plans
            else []
        )
        if not gate:
            print_report(f"{phase} 未着手", counts)
            continue
        issues = previous_issues(root, gates, scope, phase, decisions)
        issues.extend(review_problems(root, phase, gate, decisions, gates))
        checked, target_problems = stored_target_checks(root, gates, phase)
        issues.extend(target_problems)
        status = "保留（再確認）" if issues else gate.status
        details = publication_details(gate, stale=bool(issues) or gate.restart_required) if phase == "release" else []
        if phase in TEST_SOURCES and phase not in plans:
            counts = ["初回記録なし"]
        if gate.status == "保留" and not gate.issues and not issues:
            action = "start" if gate.restart_required else "finish"
            details.append(f"保留要因を解消した。{action} で再判定する")
        details.extend(resources.summary(phase, legacy=gate.external_entry is None))
        if gate.change_plan:
            details.append(f"リリース後の変更 {gate.change_plan['record']} — 現行リリース版 {gate.change_plan.get('version', '未登録')}")
        details.extend(change_control.summary(gate.change_review))
        print_report(f"{phase} {status}  {display_datetime(gate.updated)}",
                     list(dict.fromkeys([*details, *issues, *gate.issues, *counts])), gate.note)
        relevant = (set(gate.linked_issues) | set(gate.document_issues) | gate.exclusion_decisions.keys()
                    | gate.entry_decisions.keys() | gate.finish_decisions.keys() | gate.decision_deadlines.keys()
                    | decisions.scoped_ids(phase))
        if relevant:
            print(f"  課題 ID {', '.join(sorted(relevant))}")
        if gate.targets:
            print(f"  対象 ID {', '.join(gate.targets)}")
        for key, result in checked.items():
            print(f"  着手時の照合 {key} — {result}")
        for label, files in (
            ("入力", gate.inputs),
            ("決定の参照資料", gate.obligation_evidence),
            ("設計図・付表", gate.design_inputs or {}),
            ("文書", gate.documents),
            ("証跡", gate.evidence),
        ):
            for path in files:
                print(f"  {label} {path}")
    return 0


def entry_problems(root, phase, gate, gates, decisions):
    """Recheck entry decisions before an in-phase task or test uses its inputs."""
    due, problems, _, _ = required_decisions(root, phase, gate, gates, decisions, gate.inputs, (), point="start")
    entry, pending = decisions.check(phase, gate, finish=False, obligations=due)
    problems.extend(pending)
    problems.extend(changed_decisions(gate.entry_decisions, entry, "start"))
    problems.extend(changed_files(root, gate.inputs, gate.obligation_evidence, gate.design_inputs or {}))
    problems.extend(previous_issues(root, gates, gate.scope, phase, decisions))
    return problems


def journal_action(args, root, conn, gates):
    journal.ensure_schema(conn)
    if args.command == "test-plan":
        return journal.register(conn, root, args, gates, TEST_SOURCES)
    plans = journal.plans_for(conn, args.work_id)
    attempts = journal.attempts_for(conn, args.work_id)
    starting = args.command in {"test-begin", "test-run"}
    preparing = args.command == "test-prepare"
    if starting or preparing:
        phase = args.phase
    else:
        run = journal.lookup(attempts, args.run_id)
        if args.command == "test-result":
            if args.interrupted and args.outcome != "判定不能":
                raise ValueError("中断した試行は判定不能として事実と根拠を記録する")
            if run.start.get("command") and not (args.interrupted and args.outcome == "判定不能"):
                raise ValueError(
                    "自動試行は test-run が記録する。強制終了時は --interrupted と判定不能で中断理由を記録する"
                )
            return journal.record(
                conn,
                root,
                run,
                args.outcome,
                args.actual,
                args.evidence,
                plans[run.phase],
                TEST_SOURCES,
                requires_rerun=args.interrupted,
                work=args.work_id,
            )
        phase = run.phase
    # A downstream dependency can prevent the very first operation from being executed.
    gate = gates.get(phase)
    checked = {}
    if preparing and args.interrupted:
        return preparation.start(conn, root, args, plans, attempts, TEST_SOURCES, gate.mode if gate else "production")
    if gate and gate.status == "通過":
        raise ValueError(f"{phase} の再着手を start で確認する")
    if not ((starting and args.blocked) or (preparing and args.confirm_case)):
        if not gate or gate.restart_required:
            raise ValueError(f"{phase} の着手を start で確認する")
        decisions = IssueDecisions.read(root, args.work_id)
        problems = entry_problems(root, phase, gate, gates, decisions)
        checked, target_problems = stored_target_checks(root, gates, phase)
        problems.extend(target_problems)
        if problems:
            raise ValueError("、".join(problems))
    if preparing:
        if not args.confirm_case:
            resources = readiness.Review.read(root, args.work_id, conn)
            if changes := resources.entry_changes(phase, gate.external_entry):
                raise ValueError("、".join(changes))
        return preparation.start(conn, root, args, plans, attempts, TEST_SOURCES, gate.mode if gate else "production")
    if starting:
        target_inputs = trial_sources(gates, phase) if gate and not args.blocked else {}
        resources = None
        if not args.blocked:
            resources = readiness.Review.read(root, args.work_id, conn)
            if changes := resources.entry_changes(phase, gate.external_entry):
                raise ValueError("、".join(changes))
        return journal.begin(conn, root, args, plans, attempts, TEST_SOURCES, target_inputs, checked, resources,
                             mode=gate.mode if gate else "production")
    changes = readiness.Review.read(root, args.work_id, conn).trial_changes(phase, run)
    if changes:
        raise ValueError("、".join(changes))
    return journal.rejudge(conn, root, args, run, plans, attempts, TEST_SOURCES)


def main() -> int:
    parser = argparse.ArgumentParser(description="RDC の工程の着手と完了を判定する。プロジェクトルートで実行する。")
    commands = parser.add_subparsers(dest="command", required=True)
    start = commands.add_parser("start", help="入力と前工程の通過を確認し、今回の工程を登録する")
    finish = commands.add_parser("finish", help="工程文書、証跡、完了条件を確認する")
    status = commands.add_parser("status", help="作業 ID の工程ごとの判定を表示する")
    for command in (start, finish, status):
        command.add_argument("--work-id", required=True)
    for command in (start, finish):
        command.add_argument("--phase", required=True, choices=PHASE_ORDERS["production"])
        command.add_argument("--issue-id", action="append", default=[],
                             help="この工程に関連付ける追加の課題 ID。複数指定可")
    start.add_argument("--mode", required=True, choices=PHASE_ORDERS)
    start.add_argument("--scope", required=True, help="作業範囲の工程 ID を順番にカンマ区切りで指定する")
    start.add_argument("--target-id", action="append", default=[])
    start.add_argument("--input-evidence", action="append", type=Path, default=[])
    start.add_argument("--target-map", type=Path, help="独自書式の対象 ID と確認済み箇所を対応付けた Markdown")
    start.add_argument("--post-release", action="store_true", help="リリース後の変更として変更前の版を登録する")
    start.add_argument("--change-record", type=Path, help="この作業 ID の変更記録 Markdown（既定は .compass/records/changes/<work-id>.md）")
    finish.add_argument("--document", action="append", type=Path, default=[])
    finish.add_argument("--evidence", action="append", type=Path, default=[])
    finish.add_argument("--review", required=True, choices=("confirmed", "pending"))
    finish.add_argument("--note", default="")
    journal.arguments(commands, tuple(TEST_SOURCES))
    preparation.arguments(commands, tuple(TEST_SOURCES))
    readiness.arguments(commands)
    args = parser.parse_args()

    root = Path.cwd()
    database = root / DATABASE
    try:
        if not args.work_id.strip():
            raise ValueError("空欄以外の作業 ID を指定する")
        if any(not ISSUE_ID.fullmatch(key) for key in getattr(args, "issue_id", [])):
            raise ValueError("--issue-id には Q-001 形式の課題 ID を個別に指定する")
        if args.command in {"status", "test-report"}:
            if not database.is_file():
                print("初回記録なし" if args.command == "test-report" else "判定記録がない")
                return 0
            with closing(sqlite3.connect(f"{database.as_uri()}?mode=ro", uri=True)) as conn:
                conn.execute("BEGIN")
                plans = journal.plans_for(conn, args.work_id)
                attempts = journal.attempts_for(conn, args.work_id) if plans else {}
                if args.command == "test-report":
                    upstream = {}
                    if acceptance.PHASE in plans and args.phase in (None, acceptance.PHASE):
                        gates = load_gates(conn, args.work_id)
                        if gate := gates.get(acceptance.PHASE):
                            try:
                                upstream = acceptance.source_items(root, trial_sources(gates, acceptance.PHASE), gate.mode)
                            except (OSError, ValueError) as error:
                                print(f"現在の条件原本は未照合。試行時の記録を表示する。{error}")
                    print(journal.report(plans, attempts, args.phase, upstream=upstream))
                    return 0
                return show_status(root, args.work_id, load_gates(conn, args.work_id), plans, attempts)

        if args.command not in {"start", "readiness-review"} and not database.is_file():
            raise ValueError("工程の着手を start で確認する")
        database.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(database, timeout=15)) as conn:
            conn.execute(
                "CREATE TABLE IF NOT EXISTS phase_gates ("
                "work_id TEXT NOT NULL, phase TEXT NOT NULL, value TEXT NOT NULL, "
                "PRIMARY KEY (work_id, phase))"
            )
            with conn:
                conn.execute("BEGIN IMMEDIATE")
                gates = load_gates(conn, args.work_id)
                if args.command == "readiness-review":
                    readiness.register(conn, root, args.work_id, args.inventory, args.reviewer, gates=gates)
                    print("外部準備一覧と確認者・証跡の版を登録した")
                    return 0
                if args.command == "readiness-check":
                    gate = gates.get(args.phase)
                    if not gate or gate.restart_required or gate.status == "通過":
                        raise ValueError(f"{args.phase} の着手を start で確認する")
                    decisions = IssueDecisions.read(root, args.work_id)
                    problems = entry_problems(root, args.phase, gate, gates, decisions)
                    resources = readiness.Review.read(root, args.work_id, conn)
                    problems.extend(resources.entry_changes(args.phase, gate.external_entry))
                    assessment = resources.assess(args.phase, "task", args.task_id)
                    problems.extend(assessment.problems)
                    if problems:
                        raise ValueError("、".join(problems))
                    print_report(f"{args.task_id} 着手可", assessment.details)
                    return 0
                if args.command in journal.COMMANDS or args.command == "test-prepare":
                    reply = journal_action(args, root, conn, gates)
                else:
                    action = start_phase if args.command == "start" else finish_phase
                    decision = action(args, root, conn, gates)
            if args.command == "test-prepare":
                if isinstance(reply, journal.Attempt):
                    print(f"{reply.name} {reply.phase}/{reply.case} 当初判定 {reply.original}")
                    defects.project(root, reply.name)
                    return 0
                if not reply.result:
                    print(f"{reply.name} {reply.phase}/{reply.group} 準備開始", flush=True)
                    preparation.execute(conn, root, reply)
                print(preparation.summary(reply))
                defects.project(root, phase=args.phase)
                return int(not reply.result["ok"])
            if args.command in journal.COMMANDS:
                if isinstance(reply, journal.Attempt):
                    kind = "初回" if reply.start["ordinal"] == 1 else "再試験"
                    print(f"{reply.name} {reply.phase}/{reply.case} {kind}", flush=True)
                    if args.command == "test-run":
                        result = journal.execute_command(
                            conn, root, args.work_id, reply, TEST_SOURCES
                        )
                        defects.project(root, reply.name)
                        return result
                else:
                    print(reply)
                    if args.command in {"test-result", "test-rejudge"}:
                        defects.project(root, args.run_id)
                return 0
        print_report(f"{args.phase} {decision.status}", decision.details, decision.note)
        return int(decision.status == "保留")
    except (OSError, ValueError, sqlite3.Error) as error:
        print(f"保留 — {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
