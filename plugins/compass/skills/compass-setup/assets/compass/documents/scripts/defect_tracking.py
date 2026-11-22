# /// script
# requires-python = ">=3.10"
# dependencies = ["markdown-it-py==4.0.0"]
# ///
"""Project immutable trial observations and append supported defect dispositions."""

import argparse
import html
import json
import os
import re
import sqlite3
import sys
from contextlib import closing
from dataclasses import dataclass, field
from pathlib import Path
from tempfile import NamedTemporaryFile

sys.dont_write_bytecode = True
import test_history as journal
import test_preparation as preparation
from check_document import concrete_release_field, markdown_table_cells
from gate_snapshot import DATABASE, digest
from issue_log import ledger_lock
from rdc_dates import display_datetime


PHASES = {"unit-testing": "単体試験", "integration-testing": "結合試験", "system-testing": "総合試験"}
LEGACY_LEDGER = DATABASE.with_name("defect-log.md")
LEDGERS = {phase: DATABASE.with_name(f"{phase}-defect-log.md") for phase in PHASES}
TEMPLATES = Path(__file__).resolve().parents[1] / "templates"
LEGACY_SECTIONS = {"変更履歴", "不具合一覧", "観測と再試験", "処置履歴"}
CATEGORIES = ("製品設計", "製品実装", "試験手順・期待結果", "試験データ", "環境・依存先", "操作・判定")
STATES = {"diagnose": "原因確認", "fix": "再試験待ち", "resolve": "解決",
          "duplicate": "重複", "accept": "例外受容", "handoff": "未解決・引継ぎ", "reopen": "再調査"}
TERMINAL = {"resolve", "duplicate", "accept"}


@dataclass
class Incident:
    work: str
    first: journal.Attempt
    origin: journal.Attempt
    observed: dict
    runs: list[journal.Attempt] = field(default_factory=list)
    events: list[dict] = field(default_factory=list)
    event_id: int = 0

    @property
    def key(self):
        return f"D-{self.origin.number:06d}"

    @property
    def latest(self):
        return self.events[-1] if self.events else {}

    @property
    def requires_disposition(self):
        return any(record.get("disposition_required") and record["outcome"] != "合格"
                   for record in [self.origin.result, *self.origin.reviews])

    def current(self, action):
        for event in reversed(self.events):
            if event["action"] == action:
                return event
            if event["action"] == "reopen" or (action == "fix" and event["action"] == "diagnose"):
                break
        return {}


def table_exists(conn, name):
    return conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone()


def ensure_events(conn):
    conn.execute("CREATE TABLE IF NOT EXISTS test_defect_events (id INTEGER PRIMARY KEY, "
                 "run INTEGER NOT NULL REFERENCES test_attempts(id), data TEXT NOT NULL)")
    for verb in ("UPDATE", "DELETE"):
        conn.execute(f"CREATE TRIGGER IF NOT EXISTS test_defect_no_{verb} BEFORE {verb} "
                     "ON test_defect_events BEGIN SELECT RAISE(ABORT, 'RDC defect history is append-only'); END")


def incidents_for(conn):
    incidents = {}
    if not table_exists(conn, "test_attempts"):
        return incidents
    # A durable RUN number is unique across phases and projects' work IDs in this database.
    # Reading the original observations also recovers earlier ledgers without inventing causes.
    for work, in conn.execute("SELECT DISTINCT work_id FROM test_attempts ORDER BY work_id"):
        observations = {}
        for history in journal.attempts_for(conn, work).values():
            active = None
            shared = set()
            for run in history:
                if not run.result:
                    continue
                observed = next((row for row in [run.result, *run.reviews] if row["outcome"] != "合格"), None)
                if observed:
                    number = run.result.get("preparation_origin", run.number)
                    active = f"D-{number:06d}"
                    if number == run.number:
                        incidents[active] = Incident(work, history[0], run, observed)
                    if run.start.get("shared_block"):
                        shared.add(active)
                if active:
                    for key in shared | {active}:
                        observations.setdefault(key, []).append(run)
        for key, runs in observations.items():
            incidents[key].runs = sorted(runs, key=lambda run: run.number)
    if table_exists(conn, "test_defect_events"):
        for serial, number, data in conn.execute("SELECT id,run,data FROM test_defect_events ORDER BY id"):
            item = incidents[f"D-{number:06d}"]
            item.events.append(json.loads(data))
            item.event_id = serial
    return dict(sorted(incidents.items(), key=lambda item: item[1].origin.number))


def state(event):
    if not event:
        return "調査中"
    if event.get("rejudge"):
        return "再判定で解消"
    return STATES[event["action"]]


def confirmed_runs(event):
    return event.get("retest", []) + event.get("rejudge", [])


def proof_runs(incidents):
    return {run.name: run for item in incidents.values() for run in item.runs}


def withdrawn(event, runs):
    return any(name not in runs or runs[name].final != "合格" for name in confirmed_runs(event))


class TrialField(str):
    """Inline Markdown from the saved case, including its literal inputs and line breaks."""


def observation_rows(item):
    for run in item.runs:
        first = run.start.get("ordinal", 1 if run.number == item.first.number else 2) == 1
        kind = "初回" if first else "再試験"
        reason = run.start["reason"]
        if run.result.get("drift"):
            reason += f" 申告判定 {run.result['reported']}。{run.result['drift']}"
        prefix = [item.key, run.phase, run.case, run.name]
        fields = [TrialField(value) for value in journal.trial_snapshot(run, combined=False)]
        observed = [run.start["version"], *fields, run.start["operation"], run.result["actual"]]
        judgements = [(kind, run.result["at"], run.original, reason)]
        judgements.extend(("再判定（同一証跡）", r["at"], r["outcome"], r["reason"]) for r in run.reviews)
        for label, when, outcome, basis in judgements:
            row = [*prefix, label, display_datetime(when), *observed, outcome, basis, run.result["log"]]
            revision = ([when, item.key, f"{label} {run.name} {outcome}"]
                        if label != "初回" or run.number != item.origin.number else None)
            yield row, revision


def render(incidents, phase, preparations=()):
    revisions, overview, observations, events = [], [], [], []
    runs = proof_runs(incidents)
    representatives = {i.origin.start["shared_block"]["incident"]: i.key for i in incidents.values()
                       if i.origin.start.get("shared_block")}
    recovered = {p.result["recovered"]: p for p in preparations if p.result.get("recovered")}
    for check in preparations:
        if check.phase != phase or not check.result:
            continue
        incident = check.result.get("incident") or check.result.get("recovered")
        if not incident:
            continue
        key = representatives.get(incident, incident)
        cases = "、".join(check.start["cases"])
        at = check.result["at"]
        status = "共通準備成功" if check.result["ok"] else "共通準備失敗"
        if key == check.name:
            repair = recovered.get(incident)
            overview.append([key, check.work, phase, "対象 " + cases, "", "", "", display_datetime(at), status,
                             "再準備済み" if repair else "ケースの実施不能は未確認", "未分類", "", "",
                             repair.start["version"] if repair else "", "", "", "", ""])
        revisions.append([at, key, f"{status} {check.name}"])
        observations.append([key, phase, cases, "", "共通準備", display_datetime(at), check.context,
                             "対象 " + cases, check.group, "", "", check.name + " " + journal.encoded(check.start["command"]),
                             check.result["actual"], status, check.start["reason"], check.result["log"]])
    for key, item in incidents.items():
        origin, latest = item.origin, item.latest
        if origin.phase != phase:
            continue
        diagnosis, fix = item.current("diagnose"), item.current("fix")
        block = origin.start.get("shared_block", {})
        cases = origin.case
        if block:
            confirmed = dict.fromkeys(r.case for r in item.runs if r.result.get("preparation_origin") == origin.number)
            cases = "対象 " + "、".join(block["cases"]) + " ／ 実施不能を確認 " + "、".join(confirmed)
        overview.append([key, item.work, origin.phase, cases,
                         item.first.name, display_datetime(item.first.start["at"]),
                         origin.name, display_datetime(item.observed["at"]), item.observed["outcome"],
                         "解決根拠を再確認" if withdrawn(latest, runs) else state(latest),
                         diagnosis.get("category", "未分類"), diagnosis.get("cause", ""),
                         fix.get("change", ""), fix.get("version", ""), latest.get("target", ""),
                         "、".join(confirmed_runs(latest)), latest.get("owner", ""), latest.get("next_action", "")])
        revisions.append([item.observed["at"], key, "発見 " + origin.name])
        for row, revision in observation_rows(item):
            observations.append(row)
            if revision:
                revisions.append(revision)
        for event in item.events:
            label = state(event)
            revisions.append([event["at"], key, label])
            events.append([key, display_datetime(event["at"]), label,
                           " ".join(filter(None, (event.get("category"), event.get("cause")))),
                           event.get("change") or event.get("reason", ""), event.get("version", ""),
                           event.get("target", ""), event.get("approver", ""), event.get("impact", ""),
                           "、".join(confirmed_runs(event)), event.get("log", ""), event.get("owner", ""),
                           event.get("next_action", "")])
    history = [[display_datetime(when), key, change] for when, key, change in sorted(revisions)]
    rows = {"変更履歴": history, "不具合一覧": overview, "観測と再試験": observations, "処置履歴": events}
    output, heading = [], ""
    template = TEMPLATES / LEDGERS[phase].name
    for line in template.read_text(encoding="utf-8").splitlines():
        if line.startswith("## "):
            heading = line[3:]
        # The blank row in each template table identifies where its records belong.
        if line.startswith("|") and not line.replace("|", "").strip() and heading in rows:
            for row in rows[heading]:
                cells = [journal.cell(value if isinstance(value, TrialField) else html.escape(str(value), quote=False),
                                      pipe=r"\|") for value in row]
                output.append("| " + " | ".join(cells) + " |")
        else:
            output.append(line)
    return "\n".join(output) + "\n"


def write_projection(ledger, content):
    if ledger.is_file() and ledger.read_bytes() == content:
        return
    with NamedTemporaryFile(dir=ledger.parent, delete=False) as tmp:
        path = Path(tmp.name)
        try:
            tmp.write(content)
            tmp.flush()
            os.fsync(tmp.fileno())
        except BaseException:
            tmp.close()
            path.unlink(missing_ok=True)
            raise
    try:
        path.replace(ledger)
    finally:
        path.unlink(missing_ok=True)


def legacy_rows(source):
    """Locate the old register's facts. A template with blank table rows is also empty."""
    rows = []
    section, headers = "", []
    title = overview = custom = False
    for raw in source.splitlines():
        line = raw.strip()
        if not line:
            continue
        if line == "# 不具合管理表":
            title = True
        elif line.startswith("## "):
            section, headers = line[3:], []
            if section != "文書情報" and section not in LEGACY_SECTIONS:
                custom = True
        elif not line.startswith("|"):
            custom = True
        elif not headers:
            headers = markdown_table_cells(line)
            if section == "不具合一覧" and "不具合 ID" in headers:
                overview = True
        elif line.strip("| :-\t"):
            row = dict(zip(headers, markdown_table_cells(line)))
            if section == "文書情報" and row.get("項目") in {"正本", "証跡"}:
                continue
            if section in LEGACY_SECTIONS and re.fullmatch(r"D-[0-9]+", row.get("不具合 ID", "")):
                rows.append(row)
            else:
                custom = True
    return rows, title and overview and not rows and not custom


def missing_legacy_references(rows, incidents):
    missing = set()
    owners = {run.name: (item.work, run.phase, run.case)
              for item in incidents.values() for run in (item.first, *item.runs)}
    for row in rows:
        key = row["不具合 ID"]
        item = incidents.get(key)
        if item is None:
            missing.add(key)
            continue
        origin = item.origin
        expected = {"作業 ID": item.work, "発見工程": origin.phase, "工程": origin.phase, "ケース ID": origin.case,
                    "ケース初回 RUN": item.first.name, "発見 RUN": origin.name}
        for label, value in expected.items():
            saved = row.get(label)
            if saved and saved != journal.cell(html.escape(value, quote=False), pipe="|"):
                missing.add(f"{key}／{label} {saved}")
        revision = re.match(r"(?:発見|再試験|再判定（同一証跡）) (RUN-[0-9]+)(?: |$)", row.get("変更内容", ""))
        run = row.get("RUN") or (revision.group(1) if revision else "")
        if run and owners.get(run) != (item.work, origin.phase, origin.case):
            missing.add(f"{key}／{run}")
        for name in re.findall(r"RUN-[0-9]+", row.get("処置を確認した RUN", "") + " " + row.get("確認 RUN", "")):
            if name not in owners or owners[name][0] != item.work:
                missing.add(f"{key}／{name}")
        target = row.get("代表 ID")
        if target and (target not in incidents or incidents[target].work != item.work):
            missing.add(f"{key}／{target}")
    return sorted(missing)


def check_legacy(legacy, incidents):
    if not legacy.is_file():
        return False
    recovery = (f"{DATABASE.as_posix()} を復元するか、旧表の記録と証跡を照合して手動で移行し、"
                "旧表を別名で保存してから再実行する")
    try:
        source = legacy.read_text(encoding="utf-8-sig")
    except UnicodeError as error:
        raise ValueError(f"旧不具合管理表 {LEGACY_LEDGER.as_posix()} を UTF-8 として読めない。{recovery}") from error
    if not source.strip():
        return False
    rows, empty = legacy_rows(source)
    if empty:
        return False
    missing = missing_legacy_references(rows, incidents)
    if missing or not incidents:
        details = "、".join(missing) or "旧表の記録"
        raise ValueError(f"旧不具合管理表 {LEGACY_LEDGER.as_posix()} に対応する試験履歴がない。{details}。{recovery}")
    return True


def project(root, run_id=None, *, phase=None, show_counts=False):
    """Publish one snapshot under the existing shared lock after the trial or decision commit."""
    root = root.resolve()
    db, legacy = root / DATABASE, root / LEGACY_LEDGER
    if not db.exists() and not legacy.is_file() and not (root / ".compass/README.md").is_file():
        raise ValueError("Compass の導入先プロジェクトのルートで実行する")
    lock = legacy.with_suffix(".lock")
    if lock.resolve() != lock:
        raise ValueError("不具合管理表の保存先を確認する")
    phases = (phase,) if phase else PHASES
    primary_number = None
    with ledger_lock(legacy):
        incidents = {}
        preparations = []
        if db.exists():
            with closing(sqlite3.connect(f"{db.as_uri()}?mode=ro", uri=True, timeout=15)) as conn:
                conn.execute("BEGIN")
                incidents = incidents_for(conn)
                preparations = list(preparation.history(conn, "ORDER BY p.id"))
                if run_id:
                    run = conn.execute("SELECT a.phase,r.data FROM test_attempts a "
                                       "LEFT JOIN test_results r ON r.run=a.id WHERE a.id=?",
                                       (run_id.removeprefix("RUN-"),)).fetchone()
                    if not run:
                        raise ValueError(f"試験履歴に実行 ID がない。{run_id}")
                    primary_number = json.loads(run[1]).get("preparation_origin") if run[1] else None
                    # A rejudgment can withdraw a confirmation on a different phase's primary defect.
                    phases = {run[0]}
                    phases.update(i.origin.phase for i in incidents.values() if run_id in confirmed_runs(i.latest))
        old_report = check_legacy(legacy, incidents)
        projections = {}
        for selected in phases:
            ledger = root / LEDGERS[selected]
            if ledger.resolve() != ledger or (ledger.exists() and not ledger.is_file()):
                raise ValueError(f"不具合管理表の保存先を確認する。{ledger}")
            projections[ledger] = render(incidents, selected, preparations).encode("utf-8")
        if old_report and (not run_id or any(not ledger.exists() for ledger in projections)):
            print(f"旧不具合管理表 {LEGACY_LEDGER.as_posix()} の手動追記は旧表で確認する。", file=sys.stderr)
        for ledger, content in projections.items():
            write_projection(ledger, content)
    if run_id:
        own = incidents.get(f"D-{primary_number:06d}" if primary_number is not None else run_id.replace("RUN-", "D-"))
        items = [own] if own else [i for i in incidents.values() if any(r.name == run_id for r in i.runs)]
        for item in items:
            print(f"不具合管理表 {item.key}　{LEDGERS[item.origin.phase].as_posix()}")
    if show_counts:
        for selected in phases:
            items = [i for i in incidents.values() if i.origin.phase == selected]
            anchored = {i.origin.start["shared_block"]["incident"] for i in items if i.origin.start.get("shared_block")}
            failures = {p.result["incident"] for p in preparations if p.phase == selected and p.result and not p.result["ok"]}
            print(f"{LEDGERS[selected].as_posix()}　観測 {len(items) + len(failures - anchored)} 件")
    return incidents


def verify(root, record):
    file = root / record["log"]
    if not file.is_file() or digest(file) != record["hash"]:
        raise ValueError(f"保存済みの証跡を確認できない。{record['log']}")


def members(incidents, primary):
    return [i for i in incidents.values() if i.key == primary or i.latest.get("target") == primary]


def verify_decision(root, item, runs):
    verify(root, item.origin.result)
    for event in item.events:
        if event.get("log"):
            verify(root, event)
    if withdrawn(item.latest, runs):
        raise ValueError(f"{item.key} の解決根拠を再確認する。確認 RUN の判定が更新された")
    if item.latest.get("action") == "resolve" and any(
        r.result.get("preparation_origin") == item.origin.number and r.result["at"] > item.latest["at"]
        for r in item.runs
    ):
        raise ValueError(f"{item.key} の解決後に共通準備の実施不能が確認された。再調査する")
    for name in confirmed_runs(item.latest):
        verify(root, runs[name].result)


def completion_issues(conn, root, work, phase, checks, evidence):
    incidents = incidents_for(conn)
    preparations = list(preparation.history(conn, "WHERE p.phase=? ORDER BY p.id", (phase,)))
    problems = preparation.completion_issues(conn, root, work, phase, preparations, evidence)
    affected = [i for i in incidents.values() if i.work == work and i.origin.phase == phase]
    if not affected:
        return problems
    try:
        ledger = root / LEDGERS[phase]
        if not any(i.requires_disposition or i.events for i in affected) and not ledger.exists():
            return problems  # A pre-upgrade trial had no defect management table or disposition requirement.
        if (ledger.resolve() != ledger or not ledger.is_file()
                or ledger.read_text(encoding="utf-8") != render(incidents, phase, preparations)):
            return problems + [f"{PHASES[phase]}不具合管理表が試験・処置履歴と一致しない。"
                    f"defect_tracking.py report --phase {phase} で再生成する"]
        runs = proof_runs(incidents)
        required = {item.latest.get("target", item.key) for item in affected if item.requires_disposition}
        for key in sorted({i.latest.get("target", i.key) for i in affected}):
            group = members(incidents, key)
            for item in group:
                verify_decision(root, item, runs)
            if key not in required:
                continue
            decision = incidents[key].latest
            if decision.get("action") not in {"resolve", "accept", "handoff"}:
                problems.append(f"{key} の解決、例外受容、または未解決の引継ぎを証跡とともに記録する")
                continue
            confirmed = confirmed_runs(decision)
            checks[key] = {
                "events": {str(item.origin.number): item.event_id for item in group},
                "reviews": {str(runs[name].number): len(runs[name].reviews) for name in confirmed},
            }
            for item in group:
                evidence[item.origin.result["log"]] = item.origin.result["hash"]
                evidence.update({e["log"]: e["hash"] for e in item.events if e.get("log")})
            evidence.update({runs[name].result["log"]: runs[name].result["hash"] for name in confirmed})
    except (ValueError, OSError) as error:
        return problems + [f"不具合管理表 — {error}"]
    return problems


def validate_resolution(root, item, related, attempts, event):
    reviewed = bool(event.get("rejudge"))
    runs = event.get("rejudge") or event["retest"]
    fix = item.current("fix")
    if reviewed == bool(fix):
        raise ValueError("修正した原因には修正版の再試験、同一条件の読み違いには元 RUN の再判定が必要")
    expected = {}
    setup = {}
    for member in related:
        block = member.origin.start.get("shared_block")
        if block:
            for run in member.runs:
                if run.result.get("preparation_origin") == member.origin.number:
                    pair = (run.phase, run.case)
                    expected.setdefault(pair, []).append(run.number)
                    cause = run.start["shared_block"]
                    setup.setdefault(pair, set()).add((cause["group"], tuple(cause["environment"])))
        else:
            expected.setdefault((member.origin.phase, member.origin.case), []).append(member.origin.number)
        verify(root, member.origin.result)
        for prior in member.events:
            if prior.get("log"):
                verify(root, prior)
    actual = set()
    for name in runs:
        run = journal.lookup(attempts, name)
        pair = (run.phase, run.case)
        if pair not in expected or run is not attempts[pair][-1] or run.final != "合格":
            raise ValueError(f"{name} は影響ケースで合格を確認した最新 RUN に対応しない")
        if reviewed:
            if expected[pair] != [run.number] or not run.reviews:
                raise ValueError(f"{name} の当初証跡による再判定を確認する")
        elif (run.number <= max(expected[pair]) or run.start["at"] < fix["at"]
              or run.start["version"] != fix["version"]):
            raise ValueError(f"{name} は処置後の修正版を使った新しい RUN に対応しない")
        if pair in setup:
            if reviewed:
                raise ValueError(f"{name} の共通準備と製品操作を修正版で再試験する")
            proven = {(p["group"], tuple(p["environment"])) for p in run.start.get("preparations", [])
                      if p["at"] >= fix["at"]}
            if not setup[pair] <= proven or preparation.trial_problem(root, run):
                raise ValueError(f"{name} は処置後に共通準備を確認した版・環境の RUN に対応しない")
        verify(root, run.result)
        actual.add(pair)
    if actual != set(expected) or len(runs) != len(actual):
        raise ValueError("代表 ID に関連するすべての工程・ケースに確認 RUN を一つずつ指定する")


def disposition(conn, root, args):
    incidents = incidents_for(conn)
    item = incidents.get(args.id)
    if not item or item.work != args.work_id:
        raise ValueError(f"この作業 ID の不具合 ID を確認する。{args.id}")
    action = args.action
    event = {"action": action}
    for key, value in vars(args).items():
        if key in ("category", "cause", "change", "version", "reason", "approver", "impact", "target", "owner", "next_action"):
            event[key] = journal.required(value, key)
            if key in ("cause", "change", "reason", "approver", "impact", "owner", "next_action") and not concrete_release_field(value):
                raise ValueError(f"{key} に確認済みの内容を指定する")
        elif key in ("retest", "rejudge") and value:
            event[key] = sorted(value)
    file = None
    if hasattr(args, "evidence"):
        file = root / args.evidence
        if not file.is_file() or not file.stat().st_size:
            raise ValueError(f"確認した内容を含む証跡ファイルを指定する。{file}")
    latest = item.latest
    previous = {k: v for k, v in latest.items() if k not in {"at", "log", "hash"}}
    if previous == event and (not file or latest["hash"] == digest(file)):
        verify_decision(root, item, proof_runs(incidents))
        return item.origin.phase
    if latest.get("action") in TERMINAL and action != "reopen":
        raise ValueError(f"{item.key} は {state(latest)}。見直す場合は根拠を付けて reopen する")
    if action == "reopen" and latest.get("action") not in TERMINAL:
        raise ValueError("解決・重複・例外受容を再検討するときに reopen を指定する")
    related = members(incidents, item.key)
    verify(root, item.origin.result)
    if action in ("fix", "resolve", "accept"):
        attempts = journal.attempts_for(conn, item.work)
        pending = journal.first_pending(journal.plans_for(conn, item.work), attempts, item.origin.phase)
        if pending:
            raise ValueError("初回一巡前。残るケース " + "、".join(pending))
        if action == "fix" and not item.current("diagnose"):
            raise ValueError("根拠のある分類と原因を diagnose で記録する")
        if action == "resolve":
            validate_resolution(root, item, related, attempts, event)
    if action == "duplicate":
        target = incidents.get(event["target"])
        if (not target or target.work != item.work or target is item or target.latest.get("action") in TERMINAL
                or len(related) > 1):
            raise ValueError("同じ作業の未完了の代表 ID を指定する。重複の連鎖や循環を確認する")
    if file:
        event["log"], event["hash"] = journal.preserve_log(root, file)
    ensure_events(conn)
    event["at"] = journal.now()
    conn.execute("INSERT INTO test_defect_events(run,data) VALUES (?,?)", (item.origin.number, journal.encoded(event)))
    return item.origin.phase


def main():
    parser = argparse.ArgumentParser(description="試験の不具合管理表を更新する。導入先のプロジェクトルートで実行する。")
    commands = parser.add_subparsers(dest="action", required=True)
    report = commands.add_parser("report", help="試験工程ごとの不具合管理表を正本から再生成する")
    report.add_argument("--phase", choices=PHASES, help="指定した工程の1冊を再生成する。省略時は全3冊")
    for name in STATES:
        command = commands.add_parser(name, help=STATES[name])
        command.add_argument("--work-id", required=True)
        command.add_argument("--id", required=True, help="管理表の D-000001 形式の ID")
        if name != "resolve":
            command.add_argument("--evidence", required=True, type=Path)
        if name == "diagnose":
            command.add_argument("--category", required=True, choices=CATEGORIES)
            command.add_argument("--cause", required=True)
        elif name == "fix":
            command.add_argument("--change", required=True, help="変更内容と参照先")
            command.add_argument("--version", required=True)
        elif name == "resolve":
            proof = command.add_mutually_exclusive_group(required=True)
            proof.add_argument("--retest", action="append", help="影響ケースごとの修正版の新しい RUN")
            proof.add_argument("--rejudge", action="append", help="元の証跡で再判定した RUN")
        else:
            command.add_argument("--reason", required=True)
            if name == "duplicate":
                command.add_argument("--target", required=True)
            if name == "accept":
                command.add_argument("--impact", required=True)
                command.add_argument("--approver", required=True)
            if name == "handoff":
                command.add_argument("--owner", required=True, help="残作業を引き受ける担当者")
                command.add_argument("--next", dest="next_action", required=True, help="確認対象と次に実施する作業")
    args = parser.parse_args()
    root = Path.cwd()
    try:
        if args.action == "report":
            phase = args.phase
        else:
            db = root / DATABASE
            if not db.is_file():
                raise ValueError("試験履歴がない。試験を計画し、実際の結果を記録する")
            with closing(sqlite3.connect(f"{db.as_uri()}?mode=rw", uri=True, timeout=15)) as conn, conn:
                conn.execute("BEGIN IMMEDIATE")
                phase = disposition(conn, root, args)
        project(root, phase=phase, show_counts=True)
        return 0
    except (OSError, ValueError, sqlite3.Error) as error:
        print(f"保留 — {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
