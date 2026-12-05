"""Scoped, versioned reviews of external prerequisites. All checks use local evidence."""

import json
import re
import sqlite3
from contextlib import closing
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from issue_log import ISSUE_ID, LEDGER, PHASES, evidence_digest, read_ledger, require_text
from rdc_dates import iso_date, jst_today


TESTS = {"unit-testing", "integration-testing", "system-testing"}
REVIEWED_PHASES = TESTS | {"implementation"}
ENVIRONMENTS = ("configuration", "mock", "sandbox", "live", "device")
REAL = {"live", "device"}
KINDS = {"cloud-account", "tenant", "contract", "role", "api-key", "access", "device", "network", "service"}
FIELDS = {
    "id", "kind", "target", "access", "credential_ref", "owner", "phase", "by", "subject", "issue_id",
    "required_environment", "state", "observed_environment", "checked_on", "valid_until", "evidence",
}
IDENTITY = ("kind", "target", "access", "credential_ref", "phase", "by", "subject", "required_environment")
DATE_FIELDS = ("checked_on", "valid_until")
CASE_RESOURCE = re.compile(r"(?<![A-Za-z0-9_-])(EXT-[A-Za-z0-9][A-Za-z0-9_-]*)(?:[ \t]*\[([a-z]+)\])?")
CREDENTIAL_REF = re.compile(r"(?:env:[A-Z_][A-Z0-9_]*|(?:vault|identity|store):[A-Za-z0-9_./-]+)")
PRIVATE_VALUE = re.compile(r"[\w.+%-]+@[\w.-]+|://[^/\s]+@|\bbearer\s+\S+|-----BEGIN .*PRIVATE KEY|"
                           r"\b(?:password|passwd|token|api[_-]?key|secret)\s*=[^\s]+|[\r\n\x00]", re.I)
DATABASE = Path(".compass/records/phase-gates.sqlite3")
MARKER = "RDC-EXTERNAL "
REFERENCE_SECTIONS = {
    "investigation": ("調査結果（必須）", "制約・依存・対応判断（補足）", "未確認事項（補足）"),
    "requirements-definition": ("要件一覧（必須）", "データ・権限・外部連携の要求（補足）", "未確定事項と依存関係（補足）",
                                "受け入れ条件（本番必須）", "仮説と成功条件（試作必須）"),
    "implementation": ("設計・依存関係・設定の変更（補足）", "検証記録（必須）"),
}


def references(values):
    return {key for value in values if "外部準備" in value
            for key in re.findall(r"(?<![A-Za-z0-9_-])EXT-[A-Za-z0-9][A-Za-z0-9_-]*", value)}


def arguments(commands):
    review = commands.add_parser("readiness-review", help="作業の外部準備一覧と確認証跡を登録する")
    review.add_argument("--work-id", required=True)
    review.add_argument("--inventory", type=Path, required=True)
    review.add_argument("--reviewer", required=True, help="準備を確認した担当者名または役割")
    check = commands.add_parser("readiness-check", help="実装タスクに必要な外部準備を照合する")
    check.add_argument("--work-id", required=True)
    check.add_argument("--phase", choices=("implementation",), required=True)
    check.add_argument("--task-id", required=True)
    commands.choices["start"].add_argument("--no-external", action="store_true",
                                           help="今回の作業範囲で外部前提がないことを確認して記録する")
    for verb in ("test-begin", "test-run"):
        commands.choices[verb].add_argument("--environment", action="append", default=[], choices=ENVIRONMENTS,
                                            help="このケースで実際に使う環境。複数指定可")


def unique_fields(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("外部準備一覧に重複した欄がある")
        result[key] = value
    return result


def inventory(root, work, source):
    if PRIVATE_VALUE.search(str(source)):
        raise ValueError("外部準備一覧にはログイン値や認証情報を含まないファイル名を使う")
    path = (root / source).resolve(strict=True)
    if not path.is_relative_to(root) or not path.is_file():
        raise ValueError("案件内の外部準備一覧を指定する")
    record = json.loads(path.read_text(encoding="utf-8-sig"), object_pairs_hook=unique_fields)
    if (not isinstance(record, dict) or set(record) != {"work_id", "resources"}
            or record["work_id"] != work or not isinstance(record["resources"], list)):
        raise ValueError("一覧の作業 ID と resources 配列を確認する")
    rows = {}
    for row in record["resources"]:
        if (not isinstance(row, dict) or not set(row) <= FIELDS
                or any(not isinstance(value, str) for value in row.values())):
            raise ValueError("外部準備の欄名・型を確認する。認証情報は参照名だけを使用する")
        key = row.get("id", "")
        if not re.fullmatch(r"EXT-[A-Za-z0-9][A-Za-z0-9_-]*", key) or key in rows:
            raise ValueError("外部準備には重複しない EXT- 形式の ID が必要")
        for name in DATE_FIELDS:
            if "/" in row.get(name, ""):
                try:
                    row[name] = iso_date(row[name])
                except ValueError:
                    # Keep invalid drafts visible to their own resource. Registration checks every row.
                    pass
        rows[key] = row
    return path.relative_to(root).as_posix(), rows


def check_row(row):
    key = row["id"]
    if any(PRIVATE_VALUE.search(value) for value in row.values()):
        raise ValueError(f"{key} のログイン値・認証情報は管理先の参照名に置き換える")
    for name in ("target", "owner"):
        require_text(row.get(name, ""), f"{key} {name}")
    for name, choices in (("kind", KINDS), ("phase", PHASES), ("by", ("start", "finish", "case", "task")),
                          ("state", ("pending", "ready", "revoked")), ("required_environment", ENVIRONMENTS)):
        if row.get(name) not in choices:
            raise ValueError(f"{key} の {name} を指定する")
    point, subject = row["by"], row.get("subject", "")
    if ((point == "case" and row["phase"] not in TESTS) or (point == "task" and row["phase"] != "implementation")
            or bool(subject.strip()) != (point in {"task", "case"})):
        raise ValueError(f"{key} の期限と対象ケース・実装タスク ID を確認する")
    ref = row.get("credential_ref", "")
    if (row["kind"] == "api-key" or ref) and not CREDENTIAL_REF.fullmatch(ref):
        raise ValueError(f"{key} の認証情報には env:、vault:、store:、identity: の参照名を使う")
    if row["kind"] in {"role", "api-key"}:
        require_text(row.get("access", ""), f"{key} 必要な権限・操作")
    if row.get("issue_id") and not ISSUE_ID.fullmatch(row["issue_id"]):
        raise ValueError(f"{key} の課題 ID は Q-001 形式で指定する")
    if row.get("observed_environment") and row["observed_environment"] not in ENVIRONMENTS:
        raise ValueError(f"{key} の証跡を得た環境を指定する")
    if row["phase"] in TESTS and point == "finish" and row["required_environment"] in REAL:
        raise ValueError(f"{key} は実接続・実機で確認するケースを指定する。全件で必須なら start を使う")
    if row["state"] == "ready":
        for name in ("observed_environment", "checked_on", "evidence"):
            require_text(row.get(name, ""), f"{key} {name}")
    for name in DATE_FIELDS:
        value = row.get(name)
        if value:
            try:
                row[name] = iso_date(value)
            except ValueError:
                raise ValueError(f"{key} の {name} には YYYY/MM/DD または YYYY-MM-DD が必要") from None
    if row.get("checked_on", "") > jst_today().isoformat():
        raise ValueError(f"{key} の確認日は将来の日付")
    if row.get("valid_until") and row["valid_until"] < row.get("checked_on", ""):
        raise ValueError(f"{key} の有効期限が確認日より前")


def latest(conn, work):
    if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='readiness_reviews'").fetchone():
        return None
    found = conn.execute("SELECT data FROM readiness_reviews WHERE work_id=? ORDER BY id DESC LIMIT 1",
                         (work,)).fetchone()
    return json.loads(found[0]) if found else None


def register(conn, root, work, source=None, reviewer="start --no-external", gates=None):
    require_text(reviewer, "外部準備の確認者")
    if any(PRIVATE_VALUE.search(value) for value in (work, reviewer)):
        raise ValueError("作業 ID・確認者にはログイン値や認証情報を含めない")
    old = latest(conn, work)
    previous = old["resources"] if old else {}
    if source is None and old:
        draft = inventory(root, work, old["source"])[1] if old["source"] else {}
        if previous or draft:
            raise ValueError(f"登録済みの外部準備がある。{', '.join(previous or draft)} を readiness-review で確認する")
        return
    path, rows = inventory(root, work, source) if source is not None else ("", {})
    locked = set(gates or {})
    for phase, gate in (gates or {}).items():
        if phase in REVIEWED_PHASES:
            locked.update(gate.scope)
    for key, saved in previous.items():
        old_row = saved["row"]
        if old_row["phase"] in locked and any(
            old_row.get(name, "") != rows.get(key, {}).get(name, "") for name in IDENTITY
        ):
            raise ValueError(f"{key} の対象・必須環境は着手判定済み。範囲変更は新しい作業 ID で登録する")
    records = {}
    for key, row in rows.items():
        check_row(row)
        if row.get("issue_id"):
            ledger, _ = read_ledger(root / LEDGER)
            if not any(issue.get("課題 ID") == row["issue_id"] for issue in ledger):
                raise ValueError(f"{key} の関連課題 {row['issue_id']} を台帳で特定できない")
        old_row = previous.get(key, {})
        proof = ""
        if row.get("evidence"):
            name = (root / row["evidence"]).resolve()
            if not name.is_relative_to(root):
                raise ValueError(f"{key} の確認証跡には案件内のファイルを指定する")
            if row["state"] == "ready" or name.exists():
                _, proof = evidence_digest(root, row["evidence"])
                if name.stat().st_size == 0:
                    raise ValueError(f"{key} の確認証跡が空")
            elif old_row.get("row", {}).get("evidence") == row["evidence"]:
                proof = old_row["proof"]
        revision = old_row.get("revision", 0) + int((row, proof) != (old_row.get("row"), old_row.get("proof")))
        records[key] = {"row": row, "proof": proof, "revision": revision}
    data = {"source": path, "resources": records, "reviewer": reviewer,
            "reviewed_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
    conn.execute("CREATE TABLE IF NOT EXISTS readiness_reviews "
                 "(id INTEGER PRIMARY KEY, work_id TEXT NOT NULL, data TEXT NOT NULL)")
    conn.execute("INSERT INTO readiness_reviews(work_id,data) VALUES (?,?)", (work, json.dumps(data, ensure_ascii=False)))


def matches(row, phase, point, subject):
    if not row or row.get("phase") != phase:
        return False
    due = row.get("by")
    return point == "finish" or due == "start" or (due == point and row.get("subject") == subject)


@dataclass
class Assessment:
    versions: dict = field(default_factory=dict)
    environments: dict = field(default_factory=dict)
    problems: list = field(default_factory=list)
    details: list = field(default_factory=list)


@dataclass
class Review:
    root: Path
    record: dict | None
    draft: dict
    error: str = ""

    @classmethod
    def read(cls, root, work, conn=None):
        if conn is None:
            database = root / DATABASE
            if not database.is_file():
                return cls(root, None, {})
            with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)) as connection:
                return cls.read(root, work, connection)
        record = latest(conn, work)
        if not record or not record["source"]:
            return cls(root, record, {})
        try:
            _, draft = inventory(root, work, record["source"])
        except (OSError, ValueError) as error:
            return cls(root, record, {}, f"外部準備一覧を確認できない。{error}")
        return cls(root, record, draft)

    def assess(self, phase, point, subject=""):
        result = Assessment()
        if self.record is None:
            if phase in REVIEWED_PHASES:
                result.problems.append("外部準備の事前確認が必要。readiness-review または start --no-external を実行する")
            return result
        records = self.record["resources"]
        if self.error:
            result.problems.append(self.error)
        for key in sorted(records.keys() | self.draft.keys()):
            saved = records.get(key, {})
            row = saved.get("row", {})
            draft = self.draft.get(key)
            if not (matches(row, phase, point, subject) or matches(draft, phase, point, subject)):
                continue
            if row != draft:
                result.problems.append(f"{key} の一覧が前回の確認から変わった。readiness-review で確認する")
            if not row:
                continue
            result.versions[key] = saved["revision"]
            result.environments[key] = row["required_environment"]
            due = " ".join(filter(None, (row["by"], row.get("subject"))))
            label = f"{key} {row['target']}（{row['owner']}、{row['phase']}/{due}、{row['required_environment']}）"
            if row.get("issue_id"):
                label += " " + row["issue_id"]
            if row["state"] != "ready":
                result.problems.append(f"{label} 準備状態 {row['state']}")
            elif row["observed_environment"] != row["required_environment"]:
                result.problems.append(f"{label} 確認した環境は {row['observed_environment']}")
            elif row.get("valid_until") and row["valid_until"] < jst_today().isoformat():
                result.problems.append(f"{label} 証跡の有効期限が切れた")
            else:
                try:
                    if evidence_digest(self.root, row["evidence"])[1] != saved["proof"]:
                        raise ValueError
                except (OSError, ValueError):
                    result.problems.append(f"{label} 確認証跡が変更または消失した")
            result.details.append(label)
        return result

    def summary(self, phase, *, legacy=False):
        if self.record is None:
            if phase not in REVIEWED_PHASES:
                return []
            return ["外部準備は旧記録では未確認"] if legacy else self.assess(phase, "start").problems
        assessment = self.assess(phase, "finish")
        if not assessment.details and not assessment.problems:
            return [f"外部準備 対象なし（確認 {self.record['reviewer']}）"] if phase in REVIEWED_PHASES else []
        return [*assessment.details, *assessment.problems]

    def case_snapshot(self, work, phase, case, environments):
        assessment = self.assess(phase, "case", case)
        missing = set(assessment.environments.values()) - set(environments)
        if missing:
            assessment.problems.append(f"{case} の --environment に実際の必須環境 {', '.join(sorted(missing))} が必要")
        if assessment.problems:
            raise ValueError("、".join(assessment.problems))
        return {"work_id": work, "versions": assessment.versions, "uses": assessment.environments,
                "environments": sorted(set(environments))}

    def trial_changes(self, phase, run):
        checked = self.assess(phase, "case", run.case)
        versions = (run.start.get("external") or {}).get("versions", {})
        if checked.versions != versions or checked.problems:
            return [f"{run.case} の外部準備が試行時から変わった。同じケース ID で再試験する", *checked.problems]
        return []

    def entry_changes(self, phase, saved):
        current = self.assess(phase, "start")
        if (saved is None and phase in REVIEWED_PHASES) or (saved or {}) != current.versions:
            return ["着手時の外部準備が未確認または変更された。start で再確認する"]
        return []

    def unplanned(self, phase, cases):
        records = self.record["resources"] if self.record else {}
        return [f"{key} の必須ケース {row['subject']} が試験計画にない"
                for key, saved in records.items() for row in [saved["row"]]
                if row["phase"] == phase and row["by"] == "case" and row["subject"] not in cases]

    def reference_problems(self, keys):
        records = self.record["resources"] if self.record else {}
        problems = []
        for key in sorted(keys):
            if key not in records or key not in self.draft:
                problems.append(f"外部準備 {key} をこの作業 ID の準備一覧で確認できない")
        return problems

    def case_references(self, phase, case, conditions):
        required = {match for condition in conditions for match in CASE_RESOURCE.findall(condition)}
        problems = self.reference_problems({key for key, _ in required})
        records = self.record["resources"] if self.record else {}
        for key, environment in sorted(required):
            if key not in records:
                continue
            row = records[key]["row"]
            if not matches(row, phase, "case", case):
                problems.append(f"外部準備 {key} の適用先と {phase}/{case} の前提が一致しない")
            if environment and environment != row["required_environment"]:
                problems.append(f"外部準備 {key} が {case} の前提で指定した {environment} に一致しない")
        return problems


def snapshot_problems(root, work, phase, gate):
    review = Review.read(root, work)
    problems = review.reference_problems(gate.external_refs)
    if gate.external_entry is None:
        # Old history stays readable. A newly bound prerequisite still needs explicit entry review.
        if review.record and review.assess(phase, "finish").versions:
            problems.append("旧記録にこの外部準備の確認がない。start で再確認する")
        return problems
    for point, saved in (("start", gate.external_entry), ("finish", gate.external_finish)):
        if saved is None:
            continue
        current = review.assess(phase, point)
        problems.extend(current.problems)
        if saved != current.versions:
            problems.append(f"外部準備が前回の判定時から変わった。{point} で再判定する")
    return problems


def observation_problem(run, path):
    """Match the run's redacted observations, never copy external credentials or raw responses."""
    external = run.start.get("external") or {}
    required = {key: env for key, env in external.get("uses", {}).items() if env in REAL}
    if not required:
        return ""
    observed = set()
    with path.open(encoding="utf-8-sig", errors="replace") as stream:
        for line in stream:
            if not line.startswith(MARKER):
                continue
            try:
                item = json.loads(line[len(MARKER):], object_pairs_hook=unique_fields)
                if not isinstance(item, dict) or set(item) != {"run", "case", "resource", "environment", "observation"}:
                    continue
                if (item["run"] == run.name and item["case"] == run.case and isinstance(item["resource"], str)
                        and required.get(item["resource"]) == item["environment"] and isinstance(item["observation"], str)):
                    require_text(item["observation"], "実環境の観測")
                    if not PRIVATE_VALUE.search(item["observation"]):
                        observed.add(item["resource"])
            except ValueError:
                continue
    missing = required.keys() - observed
    return (f"{run.name} の実接続・実機の観測（RDC-EXTERNAL）が不足。{', '.join(sorted(missing))}"
            if missing else "")
