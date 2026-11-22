"""Bind system-test observations to the expected items of an acceptance condition."""

import json
import operator
import re
from collections import defaultdict
from decimal import Decimal
from unicodedata import normalize

import readiness
from check_document import cell_error, digest, item_id, read_sections, section_rows, visible_text


PHASE = "system-testing"
TARGET = "要件定義の条件 ID・項目名"
BASIS = "判定根拠（必須）"
SCOPE = "対象範囲の判定（必須）"
COLUMNS = ("条件 ID・項目名", "対応するケース・実行 ID", "判定", "確認できた範囲", "未確認の範囲・影響（該当時）")
ARROW = " → "
BULLET = re.compile(r"^(?:[-+*]\s+|[・•]\s*)")
UNOBSERVED = re.compile(
    r"未(?:実施|確認|検証|観測|測定|計測|取得|記録)|測定していない|測定なし|判定不能|実施不能|"
    r"^(?:終了コード\s*[-+]?\d+|(?:全件)?合格|成功|合格済み|期待(?:値)?(?:どおり|通り|と一致)|"
    r"pass(?:ed)?|ok|\d+\s*/\s*\d+)"
    r"(?:[。.!！]?|[（(].*[）)])$", re.IGNORECASE,
)
HTTP = re.compile(r"(?:HTTP(?:/[\d.]+)?(?:\s*ステータス(?:コード)?)?|ステータス(?:コード)?|status(?: code)?)"
                  r"\s*[=:はが]?\s*([1-5]\d{2})(?![\dA-Za-z])", re.IGNORECASE)
STATUS_EXPECTED = re.compile(r"(?:登録|受付|応答)(?:時)?(?:は|が|で|\s)+([1-5]\d{2})(?![\dA-Za-z件])")
QUANTITY = r"(-?\d+(?:\.\d+)?)\s*(ミリ秒|秒|分|ms|s|件|回|人|個|%|KB|MB|GB|bytes?)"
LIMITS = {"以内": operator.le, "以下": operator.le, "未満": operator.lt,
          "以上": operator.ge, "超": operator.gt, "<=": operator.le, "≤": operator.le,
          "<": operator.lt, ">=": operator.ge, "≥": operator.ge, ">": operator.gt,
          "最大": operator.le, "上限": operator.le, "最低": operator.ge, "最小": operator.ge, "下限": operator.ge}
MEASURE = re.compile(QUANTITY + r"(?![A-Za-z])")
POST_LIMIT = re.compile(QUANTITY + r"\s*(以内|以下|未満|以上|超)")
PRE_LIMIT = re.compile(r"(<=|>=|≤|≥|<|>|最大|上限|最低|最小|下限)\s*(?:は|が|[:=])?\s*" + QUANTITY)
TIME_MS = {"ms": 1, "ミリ秒": 1, "s": 1000, "秒": 1000, "分": 60000}


def items(value):
    """One declared outcome per visible line. Free prose is reviewed against its source."""
    return list(dict.fromkeys(
        item for line in visible_text(value).splitlines()
        if (item := BULLET.sub("", line.strip()).strip().removesuffix("。"))
    ))


def case_items(fields):
    return items(fields.get("期待結果", fields.get("期待結果・合格基準", "")))


def declared_rows(sections, title, columns):
    grouped = defaultdict(list)
    for row in section_rows(sections, title):
        target = item_id(row.get(COLUMNS[0], ""))
        value = next((row[name] for name in columns if row.get(name)), "")
        if target:
            grouped[target].extend(items(value))
    return {target: list(dict.fromkeys(parts)) for target, parts in grouped.items() if parts}


def source_items(root, sources, mode):
    if mode == "poc":
        heading, columns = "仮説と成功条件（試作必須）", ("成功条件・閾値", "成功条件")
    else:
        heading, columns = "受け入れ条件（本番必須）", ("期待結果・合格基準", "期待結果")
    grouped = defaultdict(list)
    for name in sources:
        path = root / name
        if path.suffix.lower() in {".md", ".markdown"}:
            try:
                sections = read_sections(path, duplicate_errors=[])
            except UnicodeDecodeError:
                continue  # A custom original can have a reviewed location but no readable standard table.
            for key, parts in declared_rows(sections, heading, columns).items():
                grouped[key].extend(parts)
    return {target: list(dict.fromkeys(parts)) for target, parts in grouped.items()}


def basis_items(sections):
    return declared_rows(sections, BASIS, ("受け入れ条件・成功条件",))


def condition_items(upstream, basis):
    # A single restatement may paraphrase the source; retain independent enumerated obligations.
    return list(dict.fromkeys([*upstream, *(basis if len(basis) > 1 or not upstream else ())]))


def criteria_for(upstream, documents):
    basis = defaultdict(list)
    for sections in documents:
        for target, parts in basis_items(sections).items():
            basis[target].extend(parts)
    return {target: condition_items(upstream.get(target, ()), list(dict.fromkeys(basis[target])))
            for target in upstream.keys() | basis.keys()}


def concrete(value):
    return (isinstance(value, str) and 0 < len(value) <= 32767 and bool(value.strip())
            and not re.search(r"[\x00-\x1f\x7f-\x9f\u2028\u2029\ud800-\udfff\ufffe\uffff]", value)
            and not cell_error(value, True) and not UNOBSERVED.search(value.strip()))


def quantity(number, unit):
    if unit in TIME_MS:
        return "ms", Decimal(number) * TIME_MS[unit]
    return unit, Decimal(number)


def comparison(expected, actual):
    """Check explicit status codes and unit-bearing limits. Other criteria use the recorded review."""
    expected, actual = normalize("NFKC", expected), normalize("NFKC", actual)
    statuses = set(HTTP.findall(expected) or STATUS_EXPECTED.findall(expected))
    checks = []
    if len(statuses) == 1:
        observed = set(HTTP.findall(actual))
        if not observed and re.fullmatch(r"[1-5]\d{2}", actual):
            observed.add(actual)
        checks.append(statuses == observed if len(observed) == 1 else None)
    limits = [(op, number, unit) for number, unit, op in POST_LIMIT.findall(expected)]
    limits.extend(PRE_LIMIT.findall(expected))
    for op, number, unit in limits:
        family, limit = quantity(number, unit)
        measured = {value for u, value in (quantity(*pair) for pair in MEASURE.findall(actual)) if u == family}
        checks.append(LIMITS[op](next(iter(measured)), limit) if len(measured) == 1 else None)
    if False in checks:
        return "不合格"
    return "判定不能" if None in checks else "合格"


def default_environment(run):
    used = (run.start.get("external") or {}).get("environments", ())
    return used[0] if len(used) == 1 else ""


def valid_environment(run, label, environment, path):
    external = run.start.get("external") or {}
    used = external.get("environments", ())
    if used and environment not in used:
        return False
    real = [(key, env) for key, env in readiness.CASE_RESOURCE.findall(label) if env in readiness.REAL]
    if not real and environment not in readiness.REAL:
        return True
    resources = external.get("uses", {})
    return (path is not None and path.is_file() and environment in resources.values()
            and all(resources.get(key) == env == environment
                    for key, env in real) and not readiness.observation_problem(run, path))


def assess(run, expected, facts, path):
    missing, failed = [], []
    for key in expected:
        measured = False
        for env, actual in facts.get(key, {}).items():
            if not valid_environment(run, key, env, path):
                continue
            grade = comparison(key, actual)
            measured |= grade != "判定不能"
            if grade == "不合格":
                failed.append(f"{key}{ARROW}{actual}")
        if not measured:
            missing.append(key)
    return missing, failed


def observations(run, actual, path):
    """Use a manual measurement or a matching event from this RUN. Ambiguous keys prove nothing."""
    expected = case_items(run.start["case"]["fields"])
    candidates = defaultdict(set)
    default = default_environment(run)
    single = ""
    if not run.start.get("command"):
        lines = actual.splitlines()
        labeled = False
        for line in lines:
            key, arrow, value = line.partition(ARROW)
            if arrow:
                labeled = True
                candidates[BULLET.sub("", key.strip()).removesuffix("。"), default].add(value.strip())
        if not labeled and len(expected) == 1 and len(lines) == 1:
            single = actual.strip()
    if path is not None:
        events = defaultdict(list)
        marker = b"RDC-OBSERVATION "
        with path.open("rb") as stream:
            for line in stream:
                if not line.startswith(marker):
                    continue
                try:
                    event = json.loads(line[len(marker):], object_pairs_hook=readiness.unique_fields)
                except (ValueError, RecursionError):
                    continue
                if not isinstance(event, dict) or (event.get("run"), event.get("case")) != (run.name, run.case):
                    continue
                environment = event.pop("environment", default)
                if not isinstance(environment, str) or (environment and environment not in
                        (run.start.get("external") or {}).get("environments", ())):
                    continue
                if set(event) == {"run", "case", "expected", "actual"} and isinstance(event["expected"], str):
                    key = event["expected"].strip().removesuffix("。")
                elif set(event) == {"run", "case", "actual"} and len(expected) == 1:
                    key = expected[0]
                else:
                    continue
                events[key, environment].append(event["actual"])
        for entry, values in events.items():
            if len(values) == 1 and concrete(values[0]):
                candidates[entry].add(values[0].strip())
            else:
                candidates[entry].add("")  # A competing or unusable event cannot establish this item.

    if single and not any(key == expected[0] for key, _ in candidates):
        candidates[expected[0], default].add(single)
    facts = defaultdict(dict)
    for (key, environment), values in candidates.items():
        if key in expected and len(values) == 1 and concrete(value := next(iter(values))):
            facts[key][environment] = value
    return dict(facts)


def saved_observations(run, root):
    if not run.result or run.start.get("blocked"):
        return {}
    for review in reversed(run.reviews):
        if "acceptance_observations" in review:
            return review["acceptance_observations"]
    if "acceptance_observations" in run.result:
        return run.result["acceptance_observations"]
    # Reuse only an intact historical log. The recorded outcome itself stays immutable.
    path = root / run.result["log"] if root is not None and run.result.get("log") else None
    if path is not None and (not path.is_file() or digest(path) != run.result.get("hash")):
        return {}
    return observations(run, run.result.get("actual", ""), path)


def reviewed_observations(run, root, reason):
    facts = saved_observations(run, root).copy()
    expected = case_items(run.start["case"]["fields"])
    path = root / run.result["log"]
    quotes = {}
    for line in reason.splitlines():
        key, arrow, value = line.partition(ARROW)
        key, value = key.strip().removesuffix("。"), value.strip()
        if arrow and key in expected:
            if key in quotes or not concrete(value):
                raise ValueError(f"{key} の原証跡と実測を一意に照合する")
            quotes[key] = value
    if quotes:
        pending = set(quotes.values())
        with path.open(encoding="utf-8-sig", errors="replace") as stream:
            if run.start.get("command"):
                next(stream, None)  # The journal writes the command line before the program's output.
            for line in stream:
                pending.discard(line.rstrip("\r\n"))
        if pending:
            raise ValueError("再判定の実測が元の証跡の行と一致しない。 " + "、".join(sorted(pending)))
        for key, value in quotes.items():
            facts[key] = {default_environment(run): value}
    return facts


def case_assessment(run, facts, path):
    expected = case_items(run.start["case"]["fields"])
    missing, failed = assess(run, expected, facts, path)
    source = run.start.get("acceptance_items", ())
    if run.start.get("acceptance_single_case") and len(expected) == len(source) == 1 and source != expected:
        matched = {source[0]: facts.get(expected[0], {})}
        extra_missing, extra_failed = assess(run, source, matched, path)
        missing.extend(extra_missing)
        failed.extend(extra_failed)
    return missing, failed


def scope_rows(cases, finals, declared, root):
    """Use all final cases for a condition, even when they were documented in separate files."""
    groups = defaultdict(list)
    for case, fields in cases.items():
        groups[item_id(fields[TARGET])].append((case, fields))
    rows = {}
    for target, members in groups.items():
        originals = list(declared.get(target, ()))
        for case, _ in members:
            originals.extend(getattr(finals.get(case), "start", {}).get("acceptance_items", ()))
        originals = list(dict.fromkeys(originals))
        required = dict.fromkeys(originals)
        observed = set()
        lines, links, verdicts = [], [], []
        for case, fields in members:
            required.update(dict.fromkeys(case_items(fields)))
            run = finals.get(case)
            verdicts.append(run.final if run else "未着手")
            if not run:
                links.append(case)
                continue
            links.append(f"{case} / {run.name}")
            if not hasattr(run, "start"):
                continue
            path = root / run.result["log"] if root is not None and run.result.get("log") else None
            used = (run.start.get("external") or {}).get("environments", ())
            unknown = "環境未特定" if used else run.start["version"]
            facts = saved_observations(run, root)
            if not facts and run.result and not run.start.get("blocked"):
                raw = run.result["actual"].splitlines()
                if run.start.get("command") and len(raw) == 2 and raw[-1].startswith("終了コード "):
                    raw.pop()
                if len(raw) == 1 and ARROW not in raw[0] and concrete(raw[0]):
                    location = default_environment(run) or unknown
                    lines.append(f"項目未特定{ARROW}{raw[0]}（{location}、{run.name}）")
            for label, readings in facts.items():
                labels = [label]
                if len(originals) == 1 and originals[0] != label:
                    labels.append(originals[0])  # A single upstream criterion may be restated in the case.
                for env, actual in readings.items():
                    location = env or unknown
                    if env in readiness.REAL and not valid_environment(run, "", env, path):
                        location += "申告・外部証跡未確認"
                    lines.append(f"{label}{ARROW}{actual}（{location}、{run.name}）")
                    for item in labels:
                        grade = comparison(item, actual)
                        if grade == "判定不能" or not valid_environment(run, item, env, path):
                            continue
                        observed.add(item)
                        if grade == "不合格":
                            verdicts.append(grade)
        missing = [label for label in required if label not in observed]
        if not originals:
            missing.append("条件の原文を判定根拠と照合する")
        if "不合格" in verdicts:
            verdict = "不合格"
        elif all(value == "実施不能" for value in verdicts):
            verdict = "実施不能"
        elif required and not missing and all(value == "合格" for value in verdicts):
            verdict = "合格"
        else:
            verdict = "判定不能"
        rows[target] = [target, "、".join(links), verdict, "\n".join(lines) or "観測なし",
                        "\n".join(missing) or "該当なし（全項目の観測を記録）"]
    return rows
