"""Record one real setup command for planned cases sharing the same fixture."""

import argparse
import json
import os
import re
import sqlite3
import subprocess
from contextlib import closing
from dataclasses import dataclass, field
from pathlib import Path

import readiness
import test_history as journal
from gate_snapshot import same_file_versions


def arguments(commands, phases):
    cmd = commands.add_parser("test-prepare", help="計画に登録した共通準備を確認する")
    cmd.add_argument("--work-id", required=True)
    cmd.add_argument("--phase", required=True, choices=phases)
    cmd.add_argument("--group", required=True)
    cmd.add_argument("--version", required=True)
    cmd.add_argument("--environment", action="append", default=[], choices=readiness.ENVIRONMENTS)
    cmd.add_argument("--reason", default="", help="再確認の変更・理由、または中断の観測事実")
    action = cmd.add_mutually_exclusive_group()
    action.add_argument("--confirm-case", help="このケースの前提不成立を保存済みの準備証跡で確認する")
    action.add_argument("--interrupted", metavar="PREP-ID", help="中断した準備を指定して失敗事実を回収する")
    cmd.add_argument("--evidence", type=Path, help="中断を確認した証跡。--interrupted とともに指定する")
    cmd.add_argument("argv", nargs=argparse.REMAINDER, help="初回一巡後に準備コマンドを訂正するときは -- の後に指定する")


def strings(value, label, *, allow_empty=False):
    if (not isinstance(value, list) or not (value or allow_empty)
            or any(not isinstance(part, str) or not part.strip() or "\x00" in part for part in value)):
        raise ValueError(f"共通準備 {label} に文字列の配列を指定する")
    return value


def plan_groups(root, declarations, planned):
    groups = {}
    for raw in declarations:
        text = raw.strip()
        if not text.startswith("{"):
            text = (root / text).read_text(encoding="utf-8-sig")
        spec = json.loads(text, object_pairs_hook=readiness.unique_fields)
        fields = {"phase", "id", "command", "cases"}
        if not isinstance(spec, dict) or not fields <= spec.keys() <= fields | {"inputs"}:
            raise ValueError("共通準備には phase、id、command、cases と必要に応じて inputs を指定する")
        phase, group = spec["phase"], spec["id"]
        if not isinstance(phase, str) or phase not in planned:
            raise ValueError("共通準備の phase は今回の試験計画から選ぶ")
        if not isinstance(group, str) or not re.fullmatch(r"[\w.-]+", group) or group in groups.get(phase, {}):
            raise ValueError(f"{phase} の共通準備には重複しない ID を指定する。{group}")
        cases = strings(spec["cases"], "cases")
        if len(set(cases)) != len(cases) or len(cases) < 2 or not set(cases) <= planned[phase].keys():
            raise ValueError(f"共通準備 {group} には同じ工程で前提を共有する計画ケースを2件以上指定する")
        inputs = strings(spec.get("inputs", []), "inputs", allow_empty=True)
        groups.setdefault(phase, {})[group] = {
            "cases": sorted(cases), "command": strings(spec["command"], "command"),
            "inputs": journal.baseline(root, inputs),
        }
    return groups


@dataclass
class Preparation:
    number: int
    work: str
    phase: str
    group: str
    start: dict
    result: dict = field(default_factory=dict)

    @property
    def name(self):
        return f"PREP-{self.number:06d}"

    @property
    def context(self):
        env = "、".join(self.start["environment"])
        return self.start["version"] + (f"（{env}）" if env else "")

    def proof(self):
        return {"id": self.name, "group": self.group, "work": self.work, "environment": self.start["environment"],
                "version": self.start["version"], "at": self.result["at"], "inputs": self.start["inputs"],
                "log": self.result["log"], "hash": self.result["hash"]}


def ensure_schema(conn):
    tables = {
        "test_preparations": ("id INTEGER PRIMARY KEY, work_id TEXT NOT NULL, phase TEXT NOT NULL, "
                              "group_id TEXT NOT NULL, environment TEXT NOT NULL, data TEXT NOT NULL"),
        "test_preparation_results": "preparation INTEGER PRIMARY KEY REFERENCES test_preparations(id), data TEXT NOT NULL",
    }
    for table, columns in tables.items():
        conn.execute(f"CREATE TABLE IF NOT EXISTS {table} ({columns})")
        for verb in ("UPDATE", "DELETE"):
            conn.execute(f"CREATE TRIGGER IF NOT EXISTS {table}_no_{verb} BEFORE {verb} ON {table} "
                         "BEGIN SELECT RAISE(ABORT, 'RDC preparation history is append-only'); END")
    conn.execute("CREATE INDEX IF NOT EXISTS test_preparation_scope "
                 "ON test_preparations(work_id,phase,group_id,environment,id)")


def history(conn, where="", params=()):
    if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='test_preparations'").fetchone():
        return
    rows = conn.execute("SELECT p.id,p.work_id,p.phase,p.group_id,p.data,r.data FROM test_preparations p "
                        "LEFT JOIN test_preparation_results r ON r.preparation=p.id " + where, params)
    for number, work, phase, group, start, result in rows:
        yield Preparation(number, work, phase, group, json.loads(start), json.loads(result) if result else {})


def latest(conn, work, phase, group, environment, *, version=None):
    checks = history(conn, "WHERE p.work_id=? AND p.phase=? AND p.group_id=? AND p.environment=? ORDER BY p.id DESC",
                     (work, phase, group, journal.encoded(environment)))
    return next((check for check in checks if version is None or check.start["version"] == version), None)


def verify(root, proof):
    path = root / proof["log"]
    if not path.is_file() or journal.digest(path) != proof["hash"]:
        raise ValueError(f"{proof['log']} の共通準備証跡を確認できない")


def case_checks(conn, root, args, plan, *, selected=None):
    environment = sorted(set(args.environment))
    for group, spec in plan.get("preparations", {}).items():
        if args.case_id not in spec["cases"] or (selected and group != selected):
            continue
        active = latest(conn, args.work_id, args.phase, group, environment)
        if active and not active.result:
            yield group, active
            continue
        check = active
        if check and check.start["version"] != args.version:
            check = latest(conn, args.work_id, args.phase, group, environment, version=args.version)
        if not check:
            yield group, None
            continue
        if check.result:
            verify(root, check.result)
            if not journal.unchanged_baseline(root, check.start["inputs"]):
                yield group, None
                continue
        yield group, check


def guard_case(conn, root, args, plan, data):
    blocked = []
    for group, check in case_checks(conn, root, args, plan, selected=getattr(args, "preparation_group", None)):
        if args.blocked:
            if check and check.result and not check.result["ok"]:
                blocked.append(check)
            continue
        if not check or not check.result or not check.result["ok"]:
            status = check.result.get("actual", check.name + " 実行中") if check else "現在の条件で未確認"
            raise ValueError(f"{args.case_id} の共通準備 {group} を test-prepare で確認する。{status}")
        data.setdefault("preparations", []).append(check.proof())
    if len(blocked) > 1:
        raise ValueError("複数の共通準備が失敗している。test-prepare --group と --confirm-case で確認する前提を指定する")
    if blocked:
        check = blocked[0]
        resources = readiness.Review.read(root, args.work_id, conn)
        required = set(resources.assess(args.phase, "case", args.case_id).environments.values())
        if required - set(check.start["environment"]):
            raise ValueError(f"{check.name} の環境が {args.case_id} の必須環境と一致しない")
        data["shared_block"] = {**check.proof(), "incident": check.result["incident"],
                                "cases": check.start["cases"], "actual": check.result["actual"]}


def blocked_proof(conn, root, run, observed, evidence):
    proof = run.start.get("shared_block")
    if not proof:
        return observed, evidence, None
    verify(root, proof)
    if journal.digest(root / evidence) != proof["hash"]:
        raise ValueError(f"{proof['id']} の前提を確認した試行には元の準備証跡 {proof['log']} を指定する")
    # BEGIN IMMEDIATE around result registration makes the first *completed* case
    # the permanent representative even if another case was opened earlier.
    primary = run.number
    rows = conn.execute("SELECT a.data,r.data FROM test_attempts a JOIN test_results r ON r.run=a.id "
                        "WHERE a.work_id=? AND a.phase=?", (proof["work"], run.phase))
    for start, result in rows:
        if json.loads(start).get("shared_block", {}).get("incident") == proof["incident"]:
            primary = json.loads(result)["preparation_origin"]
            break
    actual = proof["actual"]
    if observed.strip() != actual:
        actual += "。ケース確認 " + journal.required(observed, "前提確認の観測")
    return actual, proof["log"], primary


def trial_problem(root, run):
    proofs = run.start.get("preparations", [])
    if not proofs:
        return ""
    try:
        db = (root / readiness.DATABASE).resolve().as_uri() + "?mode=ro"
        with closing(sqlite3.connect(db, uri=True)) as conn:
            conn.execute("BEGIN")
            for proof in proofs:
                verify(root, proof)
                current = latest(conn, proof["work"], run.phase, proof["group"], proof["environment"],
                                 version=run.start["version"])
                if not current or current.name != proof["id"] or not journal.unchanged_baseline(root, proof["inputs"]):
                    return f"{proof['id']} の共通準備または入力が試行開始時と異なる"
    except (ValueError, OSError, sqlite3.Error) as error:
        return f"共通準備の証跡を照合できない。{error}"
    return ""


def save_result(conn, root, check, ok, actual, evidence):
    log, checksum = journal.preserve_log(root, evidence)
    result = {"at": journal.now(), "ok": ok, "actual": actual, "log": log, "hash": checksum}
    if not ok:
        result["incident"] = check.start.get("previous_failure") or check.name
    elif check.start.get("previous_failure"):
        result["recovered"] = check.start["previous_failure"]
    conn.execute("INSERT INTO test_preparation_results VALUES (?,?)", (check.number, journal.encoded(result)))
    check.result = result


def confirmed_case(conn, root, args, plans, attempts, rules, spec, check, mode):
    case = args.confirm_case
    if case not in spec["cases"] or not check or check.start["version"] != args.version:
        raise ValueError(f"{case} の前提に該当する共通準備・対象版・環境を指定する")
    if not check.result or check.result["ok"]:
        raise ValueError(f"{check.name} に確認済みの共通準備失敗がない")
    verify(root, check.result)
    past = attempts.get((args.phase, case), [])
    already = next((r for r in reversed(past) if r.start.get("shared_block", {}).get("id") == check.name), None)
    if already:
        run = already
        if run.result:
            return run
    else:
        if not journal.unchanged_baseline(root, check.start["inputs"]):
            raise ValueError(f"{check.name} の共通準備の入力が変わったため当時の前提を照合できない")
        call = argparse.Namespace(**vars(args))
        call.command, call.case_id, call.blocked = "test-begin", case, True
        call.operation, call.baseline, call.preparation_group = f"{check.name} の前提不成立を {case} で確認", None, args.group
        run = journal.begin(conn, root, call, plans, attempts, rules, {}, {}, mode=mode)
    journal.record(conn, root, run, "実施不能", check.result["actual"], check.result["log"],
                   plans[args.phase], rules, work=args.work_id)
    return run


def start(conn, root, args, plans, attempts, rules, mode):
    plan = plans.get(args.phase, {})
    spec = plan.get("preparations", {}).get(args.group)
    if not spec:
        raise ValueError(f"初回計画に共通準備がない。{args.phase}/{args.group}")
    ensure_schema(conn)
    environment = sorted(set(args.environment))
    check = latest(conn, args.work_id, args.phase, args.group, environment, version=args.version)
    reason = args.reason.strip()
    if args.interrupted:
        if not check or check.name != args.interrupted or check.start["version"] != args.version or args.argv:
            raise ValueError("中断した準備の ID、工程、環境、版を確認する")
        reason = journal.required(reason, "中断を確認した事実")
        if not args.evidence or not (root / args.evidence).is_file() or not (root / args.evidence).stat().st_size:
            raise ValueError("中断を示す空でない --evidence を指定する")
        actual = f"共通準備 {args.group} 中断。{reason}"
        if check.result:
            verify(root, check.result)
            if check.result["actual"] != actual or journal.digest(root / args.evidence) != check.result["hash"]:
                raise ValueError(f"{check.name} は別の結果で確定済み")
        else:
            save_result(conn, root, check, False, actual, args.evidence)
        return check
    if args.evidence:
        raise ValueError("中断の証跡は --interrupted PREP-ID とともに指定する")
    if args.confirm_case:
        if args.argv:
            raise ValueError("前提確認は保存済みの準備結果を指定する")
        return confirmed_case(conn, root, args, plans, attempts, rules, spec, check, mode)
    previous = latest(conn, args.work_id, args.phase, args.group, environment)
    if previous and not previous.result:
        raise ValueError(f"{previous.name} は実行中。終了後に確認する。中断を確認した場合は --interrupted で記録する")
    check = check or previous
    if args.argv and (args.argv[:1] != ["--"] or len(args.argv) < 2):
        raise ValueError("訂正する準備コマンドは -- の後に指定する")
    command = strings(args.argv[1:], "command") if args.argv else (check.start["command"] if check else spec["command"])
    paths = {**plan["baseline"], **spec["inputs"]}
    inputs = journal.baseline(root, paths)
    if check:
        verify(root, check.result)
        if (check.start["version"] == args.version and same_file_versions(root, inputs, check.start["inputs"])
                and command == check.start["command"]
                and (not reason or reason == check.start["reason"])):
            return check
    initial = journal.first_pending(plans, attempts, args.phase)
    if (check or command != spec["command"] or args.version != plan["version"]
            or not same_file_versions(root, inputs, paths)):
        if initial:
            raise ValueError("初回一巡前の共通準備の変更・再確認。残るケース " + "、".join(initial))
        journal.required(reason, "共通準備の変更・再確認の理由")
    if any(runs and not runs[-1].result for key, runs in attempts.items()
           if key[0] == args.phase and key[1] in spec["cases"]):
        raise ValueError("影響ケースで実行中の RUN を確定してから共通準備を再確認する")
    data = {"at": journal.now(), "environment": environment, "version": journal.required(args.version, "対象版"),
            "command": command, "inputs": inputs, "cases": spec["cases"], "reason": reason}
    if check and not check.result["ok"]:
        data["previous_failure"] = check.result["incident"]
    cursor = conn.execute("INSERT INTO test_preparations(work_id,phase,group_id,environment,data) VALUES (?,?,?,?,?)",
                          (args.work_id, args.phase, args.group, journal.encoded(environment), journal.encoded(data)))
    return Preparation(cursor.lastrowid, args.work_id, args.phase, args.group, data)


def execute(conn, root, check):
    directory = root / ".compass/records/test-evidence"
    if directory.resolve() != directory:
        raise ValueError("共通準備証跡の保存先を確認する")
    directory.mkdir(parents=True, exist_ok=True)
    capture = directory / f"{check.name}.in-progress.log"
    with capture.open("x+b") as log:
        log.write((check.name + " " + journal.encoded(check.start["command"]) + "\n").encode("utf-8"))
        output_start = log.tell()
        log.flush()
        try:
            env = {**os.environ, "RDC_PREPARATION_ID": check.name, "RDC_PREPARATION_GROUP": check.group,
                   "RDC_PREPARATION_VERSION": check.start["version"],
                   "RDC_PREPARATION_ENVIRONMENTS": journal.encoded(check.start["environment"])}
            proc = subprocess.run(check.start["command"], cwd=root, stdin=subprocess.DEVNULL, stdout=log,
                                  stderr=subprocess.STDOUT, env=env, check=False)
            ok = proc.returncode == 0
            actual = f"共通準備 {check.group} {'成功' if ok else '失敗'}（終了コード {proc.returncode}）"
            log.seek(0, os.SEEK_END)
            log.seek(max(output_start, log.tell() - 4096))
            lines = log.read().decode("utf-8", errors="replace").splitlines()
            if not ok and lines and lines[-1].strip():
                actual += "。" + "".join(c for c in lines[-1].strip() if c.isprintable())[:500]
        except (OSError, KeyboardInterrupt, ValueError) as error:
            ok, actual = False, f"共通準備 {check.group} 起動・実行中断。{type(error).__name__} {error}"
        if not journal.unchanged_baseline(root, check.start["inputs"]):
            ok = False
            actual += "。準備中に固定した入力が変更された"
        log.seek(0, os.SEEK_END)
        log.write(("\n" + actual + "\n").encode("utf-8"))
    with conn:
        conn.execute("BEGIN IMMEDIATE")
        save_result(conn, root, check, ok, actual, capture)
    capture.unlink()


def summary(check):
    return (f"{check.name} {check.phase} {check.context} {check.result['actual']}　対象 {'、'.join(check.start['cases'])}　"
            f"証跡 {check.result['log']}")


def completion_issues(conn, root, work, phase, preparations, evidence):
    relevant = [check for check in preparations if check.work == work]
    if not relevant:
        return []
    attempts = journal.attempts_for(conn, work)
    problems = []
    for check in relevant:
        if not check.result:
            problems.append(f"{check.name} の共通準備が実行中")
            continue
        try:
            verify(root, check.result)
            evidence[check.result["log"]] = check.result["hash"]
        except (ValueError, OSError) as error:
            problems.append(str(error))
    for (stage, case), runs in attempts.items():
        if stage != phase or runs[-1].final not in ("合格", "不合格"):
            continue
        run = runs[-1]
        if problem := trial_problem(root, run):
            problems.append(f"{case} — {problem}")
        for proof in run.start.get("preparations", []):
            evidence.update({path: checksum for path, checksum in proof["inputs"].items() if checksum is not None})
    return problems
