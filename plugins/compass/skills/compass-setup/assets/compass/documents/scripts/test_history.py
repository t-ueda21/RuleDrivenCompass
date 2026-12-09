"""Append-only trial plans, attempts and evidence used by the RDC phase gate."""

import argparse
import json
import os
import re
import shutil
import sqlite3
import subprocess
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from tempfile import NamedTemporaryFile

import acceptance
import readiness
import test_preparation as preparation
from gate_snapshot import same_file_versions
from issue_log import LEDGER
from rdc_dates import display_datetime
from check_document import (
    CASE,
    CASE_SECTION,
    LEGACY_CASE_CONTENT,
    LEGACY_RUN_COLUMNS,
    PHASE_DIR,
    RUN_COLUMNS,
    RUN_SECTION,
    TEST_CONTENT,
    TEST_OUTCOMES,
    cell_error,
    check_table,
    digest,
    item_id,
    legacy_test_headers,
    read_sections,
    section_rows,
    table_rows,
    trial_list_error,
    visible_text,
)


SUMMARY_SECTION = "初回・最終結果（必須）"
COUNT_SECTION = "判定集計（必須）"
SUMMARY_COLUMNS = (CASE, "初回の実行 ID", "初回判定", "最終の実行 ID", "最終判定", "判定区分")
COUNT_COLUMNS = ("区分", "計画数", *TEST_OUTCOMES, "未着手", "実行中")
COMMANDS = ("test-plan", "test-begin", "test-run", "test-result", "test-rejudge", "test-report")


def arguments(commands, phases):
    plan = commands.add_parser("test-plan", help="一巡する全ケース・対象版・条件を事前登録する")
    plan.add_argument("--document", required=True, action="append", type=Path)
    plan.add_argument("--shared-preparation", action="append", default=[], metavar="JSON",
                      help="共通準備の対象ケース・確認コマンドをJSONまたはJSONファイルで指定する。複数指定可")
    plan.add_argument(
        "--baseline",
        action="append",
        type=Path,
        default=[],
        help="一巡中に固定する設計・実装・試験・入力ファイル（複数可）",
    )
    begin = commands.add_parser("test-begin", help="操作前に実行 ID を発行する")
    begin.add_argument("--operation", required=True)
    begin.add_argument(
        "--blocked", action="store_true", help="前提不成立の確認を登録し、実施不能を記録する"
    )
    execute = commands.add_parser(
        "test-run", help="実行 ID を保存し、検査コマンドの終了状態・出力を記録する"
    )
    execute.add_argument(
        "argv", nargs=argparse.REMAINDER, help="-- の後に検査コマンドと引数を指定する"
    )
    execute.set_defaults(blocked=False)
    for command in (begin, execute):
        command.add_argument("--phase", required=True, choices=phases)
        command.add_argument("--case-id", required=True)
        command.add_argument("--reason", default="", help="再試験の原因・修正内容")
        command.add_argument(
            "--baseline", action="append", type=Path, help="再試験時の固定ファイル一覧を更新する"
        )
    result = commands.add_parser("test-result", help="観測結果と当初判定を一度記録する")
    result.add_argument("--outcome", required=True, choices=TEST_OUTCOMES)
    result.add_argument("--actual", required=True)
    result.add_argument("--evidence", required=True, type=Path)
    result.add_argument(
        "--interrupted", action="store_true", help="強制終了された自動試行を判定不能として確定する"
    )
    rejudge = commands.add_parser("test-rejudge", help="元の条件と同じログによる再判定を追記する")
    rejudge.add_argument("--outcome", required=True, choices=TEST_OUTCOMES[:3])
    rejudge.add_argument("--reason", required=True)
    report = commands.add_parser(
        "test-report", help="試験書に転記する実行履歴、初回・最終の判定と集計を表示する"
    )
    report.add_argument("--phase", choices=phases)
    for command in (plan, begin, execute, result, rejudge, report):
        command.add_argument("--work-id", required=True)
    for command in (plan, begin, execute, rejudge):
        command.add_argument("--version", required=True, help="試験対象の版・環境")
    for command in (result, rejudge):
        command.add_argument("--run-id", required=True)


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def encoded(value) -> str:
    return json.dumps(value, ensure_ascii=False)


def ensure_schema(conn: sqlite3.Connection) -> None:
    tables = {
        "test_plans": "work_id TEXT, phase TEXT, data TEXT NOT NULL, PRIMARY KEY(work_id, phase)",
        "test_attempts": "id INTEGER PRIMARY KEY, work_id TEXT, phase TEXT, case_id TEXT, data TEXT NOT NULL",
        "test_results": "run INTEGER PRIMARY KEY REFERENCES test_attempts(id), data TEXT NOT NULL",
        "test_reviews": "id INTEGER PRIMARY KEY, run INTEGER REFERENCES test_attempts(id), data TEXT NOT NULL",
    }
    for table, columns in tables.items():
        conn.execute(f"CREATE TABLE IF NOT EXISTS {table} ({columns})")
        for verb in ("UPDATE", "DELETE"):
            conn.execute(
                f"CREATE TRIGGER IF NOT EXISTS {table}_no_{verb} BEFORE {verb} ON {table} "
                "BEGIN SELECT RAISE(ABORT, 'RDC test history is append-only'); END"
            )
    conn.execute("CREATE INDEX IF NOT EXISTS test_work ON test_attempts(work_id,phase,case_id)")


def plans_for(conn, work):
    if not conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='test_plans'"
    ).fetchone():
        return {}
    return {
        phase: json.loads(data)
        for phase, data in conn.execute(
            "SELECT phase, data FROM test_plans WHERE work_id=? ORDER BY rowid", (work,)
        )
    }


@dataclass
class Attempt:
    number: int
    phase: str
    case: str
    start: dict
    result: dict = field(default_factory=dict)
    reviews: list = field(default_factory=list)

    @property
    def name(self):
        return f"RUN-{self.number:06d}"

    @property
    def original(self):
        return self.result.get("outcome", "実行中")

    @property
    def final(self):
        return self.reviews[-1]["outcome"] if self.reviews else self.original


def attempts_for(conn, work):
    attempts = {}
    by_number = {}
    for number, phase, case, start, result in conn.execute(
        "SELECT a.id,a.phase,a.case_id,a.data,r.data FROM test_attempts a "
        "LEFT JOIN test_results r ON r.run=a.id WHERE a.work_id=? ORDER BY a.id",
        (work,),
    ):
        run = Attempt(number, phase, case, json.loads(start), json.loads(result) if result else {})
        attempts.setdefault((phase, case), []).append(run)
        by_number[number] = run
    for number, data in conn.execute(
        "SELECT r.run,r.data FROM test_reviews r JOIN test_attempts a ON a.id=r.run "
        "WHERE a.work_id=? ORDER BY r.id",
        (work,),
    ):
        by_number[number].reviews.append(json.loads(data))
    return attempts


def required(value, label):
    if cell_error(value.strip(), True):
        raise ValueError(f"{label} に具体的な内容を指定する")
    return value.strip()


def file_name(root, raw):
    path = (root / raw).resolve()
    return path.relative_to(root).as_posix() if path.is_relative_to(root) else str(path)


def baseline(root, paths):
    result = {}
    for raw in paths:
        name = file_name(root, raw)
        try:
            result[name] = digest(root / name)
        except FileNotFoundError:
            result[name] = None
    return result


def unchanged_baseline(root, saved):
    return same_file_versions(root, saved, baseline(root, saved))


def cases_from(root, paths, rules, saved_plans):
    phases = {}
    for raw in paths:
        name = file_name(root, raw)
        sections = read_sections(root / name)
        tables = [table_rows(n) for n in sections.get(CASE_SECTION, []) if n.type == "table"]
        if len(tables) != 1:
            raise ValueError(f"{name} の {CASE_SECTION} にケースを登録する")
        table = tables[0]
        phase = next((phase for phase, rule in rules.items() if rule.case_column in table[0]), None)
        if phase is None:
            raise ValueError(f"{name} の試験工程に対応するケース列を確認する")
        template = read_sections(PHASE_DIR / phase / "references/template.md")
        expected = next(table_rows(n) for n in template[CASE_SECTION] if n.type == "table")
        records = section_rows(sections, CASE_SECTION)
        if tuple(table[0]) == legacy_test_headers(expected[0]):
            saved_cases = saved_plans.get(phase, {}).get("cases", {})
            old_headers = set(table[0])
            known = {key for key, case in saved_cases.items()
                     if case["document"] == name and case["fields"].keys() == old_headers}
            present = {item_id(row[CASE]) for row in records}
            if not present or not present <= known:
                raise ValueError(
                    f"{name} — 旧書式はこの作業 ID に保存済みのケースだけで参照できる。"
                    "ケース ID を引き継ぎ、前提・期待結果を箇条書きにし、"
                    "入力値・ファイルを使う操作に書いた連番の手順へ移行する"
                )
        errors = check_table(expected, table, required=True)
        if errors:
            raise ValueError(f"{name} — " + "、".join(errors))
        cases = phases.setdefault(phase, {})
        for row in records:
            key = required(item_id(row[CASE]), "ケース ID")
            if key in cases:
                raise ValueError(f"{phase} のケース ID が重複している。{key}")
            cases[key] = {"document": name, "fields": row}
    return phases


def external_case_problems(resources, phase, case, *field_sets):
    conditions = []
    for fields in field_sets:
        for name, value in fields.items():
            if name.startswith("前提"):
                # A literal resource name counts. A longer sample command in backticks does not.
                unquoted_ids = re.sub(r"(?<!`)`(EXT-[A-Za-z0-9][A-Za-z0-9_-]*)`(?!`)", r"\1", value)
                conditions.append(visible_text(unquoted_ids, mask_code=True))
    return resources.case_references(phase, case, conditions)


def register(conn, root, args, gates, rules):
    if not gates:
        raise ValueError("作業範囲を start で登録する")
    saved = plans_for(conn, args.work_id)
    planned = cases_from(root, args.document, rules, saved)
    resources = readiness.Review.read(root, args.work_id, conn)
    for phase, cases in planned.items():
        problems = resources.unplanned(phase, cases)
        for case, entry in cases.items():
            problems.extend(external_case_problems(resources, phase, case, entry["fields"]))
        if problems:
            raise ValueError("、".join(problems))
    scope = next(iter(gates.values())).scope
    if not planned or set(planned) != set(scope).intersection(rules):
        raise ValueError("今回の作業範囲に含まれる全試験工程のケースを一括して登録する")
    batch = sorted(planned)
    files = baseline(root, args.baseline)
    groups = preparation.plan_groups(root, args.shared_preparation, planned)
    for phase, cases in planned.items():
        definition = {
            "batch": batch,
            "version": required(args.version, "対象版"),
            "baseline": files,
            "cases": cases,
        }
        if phase in groups:
            definition["preparations"] = groups[phase]
        if phase in saved:
            original = saved[phase]
            if same_file_versions(root, original["baseline"], files):
                definition["baseline"] = original["baseline"]
            for group, spec in definition.get("preparations", {}).items():
                prior = original.get("preparations", {}).get(group, {})
                if "inputs" in prior and same_file_versions(root, prior["inputs"], spec["inputs"]):
                    spec["inputs"] = prior["inputs"]
            if original != definition:
                raise ValueError(f"{phase} の登録済み初回計画は変更できない")
            continue
        if phase in gates:
            if gates[phase].legacy_tests:
                raise ValueError(
                    "旧版の試験は初回記録なし。旧作業 ID を参照する追加の試験計画を使う"
                )
            if gates[phase].restart_required and not gates[phase].targets:
                raise ValueError(f"{phase} の対象 ID を start で照合してから初回計画を登録する")
            targets = {item_id(case["fields"][rules[phase].case_column]) for case in cases.values()}
            verified = set(gates[phase].targets)
            if not verified <= targets:
                raise ValueError(f"{phase} の計画に着手時の対象 ID が不足している")
            if verified and targets - verified:
                raise ValueError(f"{phase} の試験計画に未照合の対象 ID がある。{', '.join(sorted(targets - verified))}")
        conn.execute(
            "INSERT INTO test_plans VALUES (?,?,?)", (args.work_id, phase, encoded(definition))
        )
    return f"初回計画を登録（{sum(len(cases) for cases in planned.values())}ケース）"


def first_pending(plans, attempts, phase):
    return [
        f"{p}/{key}"
        for p in plans[phase]["batch"]
        for key in plans[p]["cases"]
        if not (attempts.get((p, key)) and attempts[p, key][0].result)
    ]


def current_cases(root, plan, phase, rules, *, case_id=None):
    planned = plan["cases"] if case_id is None else {case_id: plan["cases"][case_id]}
    paths = sorted({case["document"] for case in planned.values()})
    observed = cases_from(root, paths, rules, {phase: plan}).get(phase, {})
    if case_id is not None:
        observed = {key: case for key, case in observed.items() if key == case_id}
    target = rules[phase].case_column
    if observed.keys() != planned.keys() or any(
        item_id(case["fields"][target]) != item_id(planned[key]["fields"][target])
        for key, case in observed.items()
    ):
        raise ValueError(f"{phase} の計画ケースまたは対応する対象 ID が変更された")
    return observed


def begin(conn, root, args, plans, attempts, rules, target_inputs, target_checks, resources=None, *, mode="production"):
    phase, key = args.phase, args.case_id
    plan = plans.get(phase)
    if not plan or key not in plan["cases"]:
        raise ValueError(f"初回計画にケースがない。{phase}/{key}")
    past = attempts.get((phase, key), [])
    if past and not past[-1].result:
        raise ValueError(f"{past[-1].name} の実行結果を先に記録する")
    if past:
        pending = first_pending(plans, attempts, phase)
        if pending:
            raise ValueError("初回一巡前の再試験。残るケース " + "、".join(pending))
        required(args.reason, "再試験の原因・修正内容")
    elif args.version != plan["version"]:
        raise ValueError("初回計画の対象版と一致しない")

    entry = plan["cases"][key]
    if not past and args.baseline is not None:
        raise ValueError("初回の固定ファイルは test-plan で登録する")
    files = baseline(root, args.baseline if args.baseline is not None else plan["baseline"])
    if past:
        try:
            entry = current_cases(root, plan, phase, rules, case_id=key if args.blocked else None)[key]
        except (OSError, ValueError) as error:
            raise ValueError(f"{phase}/{key} の再試験で現在のケースを確認できない。{error}") from error
    elif not args.blocked:
        for other in plan["batch"]:
            if current_cases(root, plans[other], other, rules) != plans[other]["cases"]:
                raise ValueError("初回一巡前に試験の入力・手順・期待結果が変更された")
        if not same_file_versions(root, plan["baseline"], files):
            raise ValueError("初回一巡前に固定したファイルが変更された")
    command = None
    if args.command == "test-run":
        command = args.argv[1:] if args.argv[:1] == ["--"] else args.argv
        if not command or not command[0].strip():
            raise ValueError("-- の後に実行する検査コマンドを指定する")
    operation = encoded(command) if command else required(args.operation, "操作")
    target = item_id(entry["fields"][rules[phase].case_column])
    if not args.blocked and target not in target_checks:
        raise ValueError(f"{key} の対象 ID {target} を start で照合する")
    if target_inputs:
        files.update(target_inputs)
        ledger = LEDGER.as_posix()
        if ledger in target_inputs:
            observed = baseline(root, [ledger])
            if not same_file_versions(root, {ledger: target_inputs[ledger]}, observed):
                raise ValueError("対象資料の課題管理表が着手時から変更された")
            files.update(observed)
    data = {
        "at": now(),
        "version": required(args.version, "対象版"),
        "operation": operation,
        "reason": args.reason.strip(),
        "blocked": args.blocked,
        "case": entry,
        "baseline": files,
        "command": command,
        "ordinal": len(past) + 1,
        "target_inputs": sorted(target_inputs or {}),
        "target_check": target_checks.get(target, ""),
    }
    if phase == acceptance.PHASE and not args.blocked:
        upstream = acceptance.source_items(root, target_inputs, mode)
        basis = acceptance.basis_items(read_sections(root / entry["document"]))
        data["acceptance_items"] = acceptance.condition_items(upstream.get(target, ()), basis.get(target, ()))
        data["acceptance_single_case"] = sum(
            item_id(case["fields"][rules[phase].case_column]) == target for case in plan["cases"].values()
        ) == 1
    if resources is not None:
        problems = external_case_problems(resources, phase, key, plan["cases"][key]["fields"], entry["fields"])
        if problems:
            raise ValueError("、".join(problems))
        data["external"] = resources.case_snapshot(args.work_id, phase, key, args.environment)
    preparation.guard_case(conn, root, args, plan, data)
    cursor = conn.execute(
        "INSERT INTO test_attempts(work_id,phase,case_id,data) VALUES (?,?,?,?)",
        (args.work_id, phase, key, encoded(data)),
    )
    return Attempt(cursor.lastrowid, phase, key, data)


def lookup(attempts, name):
    for runs in attempts.values():
        for run in runs:
            if run.name == name:
                return run
    raise ValueError(f"この作業 ID の実行記録を確認する。{name}")


def preserve_log(root, raw):
    source = (root / raw).resolve(strict=True)
    directory = root / ".compass/records/test-evidence"
    if directory.resolve() != directory:
        raise ValueError("試験証跡の保存先を確認する")
    directory.mkdir(parents=True, exist_ok=True)
    temporary = NamedTemporaryFile(dir=directory, delete=False)
    path = Path(temporary.name)
    try:
        with temporary, source.open("rb") as input_file:
            shutil.copyfileobj(input_file, temporary)
        checksum = digest(path)
        target = directory / (checksum + source.suffix)
        if target.resolve() != target:
            raise ValueError("試験証跡の保存先がリンクになっている")
        if target.exists():
            if digest(target) != checksum:
                raise ValueError("保存済みの試験証跡が変更された")
        else:
            path.replace(target)
        return target.relative_to(root).as_posix(), checksum
    finally:
        path.unlink(missing_ok=True)


def condition_change(root, plan, run, rules, work=None):
    try:
        if problem := preparation.trial_problem(root, run):
            return problem
        current = current_cases(root, plan, run.phase, rules)
        if current[run.case] != run.start["case"]:
            return "ケースの手順・入力・期待結果が試行開始時と異なる"
        if not unchanged_baseline(root, run.start["baseline"]):
            return "固定ファイルが試行開始時と異なる"
        work = (run.start.get("external") or {}).get("work_id", work)
        if work:
            resources = readiness.Review.read(root, work)
            changed = resources.trial_changes(run.phase, run)
            changed.extend(external_case_problems(resources, run.phase, run.case, plan["cases"][run.case]["fields"],
                                                  run.start["case"]["fields"]))
            if changed:
                return "、".join(changed)
    except (OSError, ValueError) as error:
        return f"試行開始時の条件を照合できない。{error}"
    return ""


def record(conn, root, run, outcome, observed, evidence, plan, rules, *, requires_rerun=False, work=None):
    if run.result:
        raise ValueError(f"{run.name} の当初判定は記録済み")
    if run.start["blocked"] and outcome != "実施不能":
        raise ValueError("前提不成立として登録した試行の判定は実施不能")
    observed, evidence, primary = preparation.blocked_proof(conn, root, run, observed, evidence)
    actual = required(observed, "実際の結果・阻害理由")
    drift = "" if run.start["blocked"] else condition_change(root, plan, run, rules, work)
    log, checksum = preserve_log(root, evidence)
    if not drift and outcome in TEST_OUTCOMES[:2]:
        drift = readiness.observation_problem(run, root / log)
    data = {
        "at": now(),
        "outcome": "判定不能" if drift else outcome,
        "actual": actual,
        "reported": outcome,
        "disposition_required": True,
        "drift": drift,
        "requires_rerun": requires_rerun,
        "log": log,
        "hash": checksum,
        "source": file_name(root, evidence),
    }
    if run.phase == acceptance.PHASE and not run.start["blocked"] and not requires_rerun:
        proof = acceptance.observations(run, actual, root / log)
        data["acceptance_observations"] = proof
        extra = [f"{key}{acceptance.ARROW}{value}" for key, readings in proof.items()
                 for value in readings.values() if value not in actual]
        if extra:
            data["actual"] = "\n".join([actual, *extra])
        if outcome == "合格" and not drift:
            missing, failed = acceptance.case_assessment(run, proof, root / log)
            if failed or missing:
                data["outcome"] = "不合格" if failed else "判定不能"
                details = [label + "、".join(parts) for label, parts in (
                    ("実測が条件を満たさない。 ", failed), ("期待結果の観測が不足。 ", missing)
                ) if parts]
                data["acceptance_note"] = " ".join(details)
    if primary is not None:
        data["preparation_origin"] = primary
    conn.execute("INSERT INTO test_results VALUES (?,?)", (run.number, encoded(data)))
    run.result = data
    notes = [note for note in (drift, data.get("acceptance_note")) if note]
    return "　".join([f"{run.name} 当初判定 {run.original}　証跡 {log}", *notes])


def command_actual(capture, run, status):
    observation = None
    marker = b"RDC-OBSERVATION "
    with capture.open("rb") as stream:
        for line in stream:
            if not line.startswith(marker):
                continue
            try:
                message = json.loads(line[len(marker):], object_pairs_hook=readiness.unique_fields)
            except (ValueError, RecursionError):
                continue
            if (not isinstance(message, dict) or message.keys() != {"run", "case", "actual"}
                    or message["run"] != run.name or message["case"] != run.case):
                continue
            actual = message["actual"]
            if (not isinstance(actual, str) or not actual.strip()
                    or re.search(r"[\x00-\x1f\x7f-\x9f\u2028\u2029\ud800-\udfff\ufffe\uffff]", actual)):
                continue
            if len(actual) + len(status) + 1 > 32767:
                continue  # Oversized observations remain available in the evidence log.
            if observation is not None:
                return status  # Multiple observations for this trial have no unique summary.
            observation = actual.strip()
    return f"{observation}\n{status}" if observation else status


def execute_command(conn, root, work, run, rules):
    directory = root / ".compass/records/test-evidence"
    if directory.resolve() != directory:
        raise ValueError("試験証跡の保存先を確認する")
    directory.mkdir(parents=True, exist_ok=True)
    capture = directory / f"{run.name}.in-progress.log"
    # Keep the live capture on interruption; the attempt was already committed before launch.
    with capture.open("xb") as log:
        log.write((display_datetime(run.start["at"]) + " " + run.start["operation"] + "\n").encode("utf-8"))
        log.flush()
        requires_rerun = False
        try:
            proc = subprocess.run(
                run.start["command"],
                cwd=root,
                stdin=subprocess.DEVNULL,
                stdout=log,
                stderr=subprocess.STDOUT,
                env={**os.environ, "RDC_RUN_ID": run.name, "RDC_CASE_ID": run.case},
                check=False,
            )
            actual = f"終了コード {proc.returncode}"
            outcome = {0: "合格", 1: "不合格"}.get(proc.returncode, "判定不能")
        except (OSError, KeyboardInterrupt, ValueError) as error:
            actual = f"手順停止 {type(error).__name__} {error}"
            outcome = "判定不能"
            requires_rerun = True
        log.write(("\n" + actual + "\n").encode("utf-8"))
    if not requires_rerun:
        actual = command_actual(capture, run, actual)
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        plan = plans_for(conn, work)[run.phase]
        message = record(
            conn, root, run, outcome, actual, capture, plan, rules, requires_rerun=requires_rerun, work=work
        )
    capture.unlink()
    print(message)
    return int(run.original != "合格")


def rejudge(conn, root, args, run, plans, attempts, rules):
    if run.result.get("requires_rerun"):
        raise ValueError("起動失敗・中断の試行には再実行が必要")
    if (
        not run.result
        or run.original == "実施不能"
        or attempts[run.phase, run.case][-1].number != run.number
    ):
        raise ValueError("実施済みの最新試行を指定する。実施不能のケースは対象の操作を実行する")
    if first_pending(plans, attempts, run.phase):
        raise ValueError("初回一巡後に再判定を記録する")
    if (
        args.version != run.start["version"]
        or run.result.get("drift")
        or condition_change(root, plans[run.phase], run, rules, args.work_id)
    ):
        raise ValueError("対象版・手順・入力・期待結果が異なる。再試験を行う")
    if digest(root / run.result["log"]) != run.result["hash"]:
        raise ValueError("当初の証跡を検証できない")
    if args.outcome in TEST_OUTCOMES[:2] and (missing := readiness.observation_problem(run, root / run.result["log"])):
        raise ValueError(missing)
    data = {
        "at": now(),
        "outcome": args.outcome,
        "reason": required(args.reason, "原証跡による再判定の根拠"),
        "disposition_required": True,
    }
    if run.phase == acceptance.PHASE and args.outcome == "合格":
        proof = acceptance.reviewed_observations(run, root, data["reason"])
        missing, failed = acceptance.case_assessment(run, proof, root / run.result["log"])
        if missing or failed:
            raise ValueError(f"{run.name} の同じ証跡では合格を確認できない。再試験する。 " + "、".join([*missing, *failed]))
        data["acceptance_observations"] = proof
    conn.execute("INSERT INTO test_reviews(run,data) VALUES (?,?)", (run.number, encoded(data)))
    return f"{run.name} 再判定 {args.outcome}（当初判定 {run.original}）"


def trial_snapshot(run, *, combined):
    fields = run.start["case"]["fields"]
    separate = all(header in fields for header in TEST_CONTENT)
    details = [
        f"{name}={value}" for name, value in fields.items()
        if name != CASE and (combined or not separate or name not in TEST_CONTENT)
    ]
    if run.start.get("target_check"):
        details.append(f"対象ID照合={run.start['target_check']}")
    environments = (run.start.get("external") or {}).get("environments", [])
    if environments:
        details.append(f"実行環境={', '.join(environments)}")
    trace = " ／ ".join(details)
    if combined:
        return [trace]
    if separate:
        return [trace, *(fields[name] for name in TEST_CONTENT)]

    # The original six-column cases mixed setup and input. Keep their complete
    # source text without assigning old inputs to operations after the fact.
    old_names = next(names for source, names in LEGACY_CASE_CONTENT.items() if source in fields)
    values = [f"旧書式の原文　{trace}", f"- 旧書式の「{old_names[0]}」に一括記録（原文は照合根拠欄）"]
    for header, old_name, marker in zip(TEST_CONTENT[1:], old_names[1:], ("1. ", "- ")):
        original = fields[old_name]
        if trial_list_error(header, original) is None:
            values.append(original)
            continue
        labeled = f"{marker}旧書式の原文　{original}"
        if trial_list_error(header, labeled):
            labeled = f"{marker}旧書式の「{old_name}」に一括記録（原文は照合根拠欄）"
        values.append(labeled)
    return values


def trial_note(run, time_text=display_datetime):
    note = run.start["reason"]
    if run.result.get("drift"):
        note += f" 入力判定 {run.result['reported']}。{run.result['drift']}"
    if run.result.get("acceptance_note"):
        note += f" 入力判定 {run.result['reported']}。{run.result['acceptance_note']}"
    for review in run.reviews:
        note += f" 再判定 {time_text(review['at'])} {review['outcome']}（{review['reason']}）"
    return note.strip() or "該当なし（初回試行）"


def tables(phase, keys, attempts, *, combined=False):
    runs, summary = [], []
    for key in keys:
        history = attempts.get((phase, key), [])
        initial = history[0].original if history else "未着手"
        last = history[-1] if history else None
        outcome = last.final if last else "未着手"
        kind = "未着手"
        for index, run in enumerate(history):
            kind = "初回" if index == 0 else "再試験"
            if run.reviews:
                kind = "再判定"
            runs.append(
                [
                    run.name,
                    key if combined else run.start["case"]["fields"][CASE],
                    display_datetime(run.start["at"]),
                    run.start["version"],
                    *trial_snapshot(run, combined=combined),
                    run.start["operation"],
                    run.result.get("actual", "実行中"),
                    run.original,
                    run.result.get("log", "実行中"),
                    trial_note(run),
                ]
            )
        summary.append(
            [
                key,
                history[0].name if history else "未着手",
                initial,
                last.name if last else "未着手",
                outcome,
                kind,
            ]
        )
    return {
        RUN_SECTION: (LEGACY_RUN_COLUMNS if combined else RUN_COLUMNS, runs),
        SUMMARY_SECTION: (SUMMARY_COLUMNS, summary),
        COUNT_SECTION: (COUNT_COLUMNS, counts(((phase, key) for key in keys), attempts)),
    }


def counts(keys, attempts):
    first, final = Counter(), Counter()
    for key in keys:
        history = attempts.get(key, [])
        first[history[0].original if history else "未着手"] += 1
        final[history[-1].final if history else "未着手"] += 1
    return [
        [label, str(sum(values.values())), *(str(values[s]) for s in COUNT_COLUMNS[2:])]
        for label, values in (("初回", first), ("最終", final))
    ]


def count_lines(keys, attempts):
    return [
        " ".join([row[0], *(f"{key} {value}" for key, value in zip(COUNT_COLUMNS[1:], row[1:]))])
        for row in counts(keys, attempts)
    ]


def cell(value, *, pipe="&#124;"):
    return "<br>".join(str(value).splitlines()).replace("|", pipe)


def markdown(title, headers, rows):
    def line(values):
        # A table escape also preserves literal pipes inside inline code spans.
        return "| " + " | ".join(cell(v, pipe=r"\|") for v in values) + " |"

    return "\n".join(
        [
            f"## {title}",
            "",
            line(headers),
            line(["---"] * len(headers)),
            *(line(row) for row in rows),
        ]
    )


def report(plans, attempts, selected=None, *, upstream=None):
    blocks = []
    included = [
        (phase, key)
        for phase, plan in plans.items()
        if selected in (None, phase)
        for key in plan["cases"]
    ]
    if included:
        blocks.extend(["工程合計" if selected else "作業全体", *count_lines(included, attempts)])
    for phase, plan in plans.items():
        if selected and phase != selected:
            continue
        scope = {}
        if phase == acceptance.PHASE:
            cases = {key: entry["fields"] for key, entry in plan["cases"].items()}
            finals = {key: runs[-1] for (p, key), runs in attempts.items() if p == phase}
            cases.update({key: run.start["case"]["fields"] for key, run in finals.items()})
            documents = []
            for name in dict.fromkeys(entry["document"] for entry in plan["cases"].values()):
                try:
                    documents.append(read_sections(Path.cwd() / name, duplicate_errors=[]))
                except (OSError, ValueError):
                    continue  # An archived project's recorded cases and observations are still readable.
            criteria = acceptance.criteria_for(upstream or {}, documents)
            scope = acceptance.scope_rows(cases, finals, criteria, Path.cwd())
        for path in dict.fromkeys(case["document"] for case in plan["cases"].values()):
            keys = [key for key, case in plan["cases"].items() if case["document"] == path]
            blocks.append(f"# {phase}  {path}")
            blocks.extend(
                markdown(title, headers, rows)
                for title, (headers, rows) in tables(phase, keys, attempts).items()
            )
            if scope:
                targets = dict.fromkeys(item_id(cases[key][acceptance.TARGET]) for key in keys)
                blocks.append(markdown(acceptance.SCOPE, acceptance.COLUMNS, [scope[target] for target in targets]))
    return "\n\n".join(blocks) if blocks else "初回記録なし"


def completion_issues(root, phase, plan, attempts, documents):
    if not plan:
        return ["初回記録なし。試験前に test-plan で計画し、各試行を記録する"]
    issues = []
    planned = plan["cases"]
    seen = []
    for document in documents:
        cases = {item_id(row[CASE]): row for row in section_rows(document, CASE_SECTION)}
        seen.extend(cases)
        for key, row in cases.items():
            history = attempts.get((phase, key), [])
            if not history or history[-1].final not in TEST_OUTCOMES[:2]:
                issues.append(f"{key} の最終判定が未確定")
            elif row != history[-1].start["case"]["fields"]:
                issues.append(f"{key} の提出条件が最終試行時と異なる")
        submitted_runs = section_rows(document, RUN_SECTION)
        combined = bool(submitted_runs and tuple(submitted_runs[0]) == LEGACY_RUN_COLUMNS) and all(
            "前提" not in run.start["case"]["fields"]
            for key in cases for run in attempts.get((phase, key), [])
        )
        # table_rows has already decoded modern Markdown table escapes. Older
        # reports used an HTML entity, including inside code spans.
        pipe = "&#124;" if combined else "|"
        by_run = {run.name: run for key in cases for run in attempts.get((phase, key), [])}
        for title, (headers, rows) in tables(phase, cases, attempts, combined=combined).items():
            submitted = [table_rows(node) for node in document.get(title, []) if node.type == "table"]
            mismatch = f"{title} が試験台帳と一致しない。test-report の記録を照合する"
            if len(submitted) != 1 or tuple(submitted[0][0]) != headers:
                issues.append(mismatch)
                continue
            submitted_rows = [list(row) for row in submitted[0][1:] if any(row)]
            if title == RUN_SECTION:
                when = headers.index("実施日時")
                for row in submitted_rows:
                    run = by_run.get(row[0])
                    if not run or len(row) != len(headers):
                        continue
                    # Accept only the exact old timestamp/note for this RUN. Rounding arbitrary
                    # submitted ISO values here would also accept incorrect seconds or review history.
                    if row[when] == run.start["at"]:
                        row[when] = display_datetime(run.start["at"])
                    if run.reviews and row[-1] == cell(trial_note(run, str), pipe=pipe):
                        row[-1] = cell(trial_note(run), pipe=pipe)
            expected_rows = Counter(tuple(cell(v, pipe=pipe) for v in row) for row in rows)
            if Counter(map(tuple, submitted_rows)) != expected_rows:
                issues.append(mismatch)
    if Counter(seen) != Counter(planned.keys()):
        issues.append("提出したケースが初回に登録した計画と一致しない")
    for key in planned:
        for run in attempts.get((phase, key), []):
            if run.result:
                try:
                    unchanged = digest(root / run.result["log"]) == run.result["hash"]
                except OSError:
                    unchanged = False
                if not unchanged:
                    issues.append(f"{run.name} の保存済み証跡を確認できない")
    return issues
