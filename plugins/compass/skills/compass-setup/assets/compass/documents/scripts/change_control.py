"""Baseline and review one post-release change through its normal phase gates."""

import hashlib
import json
import re
from pathlib import Path, PureWindowsPath
from urllib.parse import unquote, urlsplit

from gate_snapshot import DATABASE, cell_error, digest
from issue_log import PHASES, cells


OVERVIEW = "変更概要"
IMPACT = "変更影響"
COLUMNS = {
    OVERVIEW: ("作業 ID", "現行リリース版", "変更内容"),
    IMPACT: ("分類", "判定", "対象ファイル", "該当箇所・理由", "確認結果・証跡"),
}
AREAS = {
    "要件・受入条件": ("requirements-definition",),
    "基本設計": ("basic-design",),
    "詳細設計・図・DB": ("detailed-design",),
    "実装・設定": ("implementation",),
    "試験・データ": ("unit-testing", "integration-testing", "system-testing"),
    "利用・運用": ("release",),
    "リリース・生成物": ("release",),
}
ACTIONS = {"更新", "追加", "削除"}
DIRECTORY = Path(".compass/records/changes")
WINDOWS_DEVICE = re.compile(r"(?:CON|PRN|AUX|NUL|CONIN\$|CONOUT\$|COM[1-9¹²³]|LPT[1-9¹²³])", re.I)


def default_record(work):
    # Existing work IDs can contain arbitrary text. Only safe single names get an automatic path.
    if (PureWindowsPath(work).name != work or work.endswith((" ", ".")) or WINDOWS_DEVICE.fullmatch(work.partition(".")[0].rstrip())
            or re.search(r'[<>:"/\\|?*\x00-\x1f]', work)):
        return None
    return DIRECTORY / (work + ".md")


def project_name(root, name):
    path = (root / name).resolve()
    if not path.is_relative_to(root) or path == root or path == root / DATABASE:
        raise ValueError(f"案件内の資料ファイルを指定する。{name}")
    return path.relative_to(root).as_posix()


def require(value, field):
    value = value.strip("`*_ ")
    if (cell_error(value, required=True) or value in {"なし", "不要", "影響なし", "変更なし"}
            or not any(c.isalnum() for c in value)
            or re.match(r"^(?:未確認|未実施|未確定|確認待ち|保留|未記入|不明|予定)(?:$|[（(\s])", value)):
        raise ValueError(f"{field} に確認済みの具体的な内容が必要。")


def read_record(root, record, work):
    """Read the two template tables without importing a Markdown renderer in the Stop hook."""
    path = root / record
    if not path.is_file():
        raise ValueError(f"変更記録を確認できない。{record}")
    tables = {}
    current = ""
    fence = ""
    raw = path.read_bytes()
    source = re.sub(r"<!--.*?(?:-->|\Z)", "", raw.decode("utf-8-sig"), flags=re.S)
    for line in source.splitlines():
        marker = re.match(r"^ {0,3}(`{3,}|~{3,})", line)
        if marker:
            if not fence:
                fence = marker[1]
            elif marker[1].startswith(fence) and not line[marker.end():].strip():
                fence = ""
            continue
        if fence:
            continue
        if line.startswith("## "):
            current = line[3:].strip()
            if current in COLUMNS:
                if current in tables:
                    raise ValueError(f"変更記録の見出しが重複。{current}")
                tables[current] = []
        elif current in COLUMNS and line.startswith("|"):
            tables[current].append(cells(line))
    for title, headers in COLUMNS.items():
        rows = tables.get(title, [])
        if (len(rows) < 3 or tuple(rows[0]) != headers or len(rows[1]) != len(headers)
                or not all(re.fullmatch(r":?-+:?", label) for label in rows[1])
                or any(len(row) != len(headers) for row in rows[2:])):
            raise ValueError(f"変更記録の「{title}」の表・列・記入行を確認する。{record}")
    overview = tables[OVERVIEW][2:]
    if len(overview) != 1 or overview[0][0] not in (work, f"`{work}`"):
        raise ValueError(f"変更概要の作業 ID を {work} に一致させる。")
    _, version, request = overview[0]
    require(version, "現行リリース版")
    require(request, "変更内容")
    rows = {area: {} for area in AREAS}
    for area, action, target, reason, proof in tables[IMPACT][2:]:
        if area not in rows or action not in ACTIONS | {"影響なし"}:
            raise ValueError(f"変更影響の分類・判定を確認する。{area} {action}")
        require(reason, f"{area} の該当箇所・理由")
        if action == "影響なし" and not target:
            name = ""
        else:
            require(target, f"{area} の対象ファイル")
            name = project_name(root, target.strip("`"))
            if name == record:
                raise ValueError(f"更新する成果物と変更記録を別に指定する。{record}")
        if name in rows[area] or (rows[area] and (not name or "" in rows[area])):
            raise ValueError(f"変更影響の判定が重複。{area} {name}")
        rows[area][name] = [action, reason, proof]
    missing = [area for area, items in rows.items() if not items]
    if missing:
        raise ValueError(f"変更影響の判定がない分類。{'、'.join(missing)}")
    if not any(row[0] in ACTIONS for items in rows.values() for row in items.values()):
        raise ValueError("リリース後に更新・追加・削除する対象ファイルを登録する。")
    return version, request, rows, hashlib.sha256(raw).hexdigest()


def registered(gates):
    return next((gate.change_plan for gate in gates.values() if gate.change_plan is not None), None)


def targets(rows):
    result = {}
    for area, items in rows.items():
        for name, (action, _, _) in items.items():
            if action == "影響なし":
                continue
            entry = result.setdefault(name, {"action": action, "areas": []})
            if action != entry["action"]:
                raise ValueError(f"同一ファイルの判定が競合。{name}")
            entry["areas"].append(area)
    return result


def compare_plan(plan, version, request, items, *, adding=False):
    if "version" in plan and (version, request) != (plan["version"], plan["request"]):
        raise ValueError("登録済みの現行リリース版・変更内容と一致しない。")
    saved = plan.get("targets", {})
    for name, old in saved.items():
        item = items.get(name)
        if not item or old["action"] != item["action"] or not set(old["areas"]) <= set(item["areas"]):
            raise ValueError(f"着手時に登録した変更対象の削除・判定変更はできない。{name}")
    if not adding:
        for name, item in items.items():
            if name not in saved or item["areas"] != saved[name]["areas"]:
                raise ValueError(f"新しい変更対象を編集する前に start で登録する。{name}")


def register(root, work, plan):
    version, request, rows, _ = read_record(root, plan["record"], work)
    items = targets(rows)
    compare_plan(plan, version, request, items, adding=True)
    saved = plan.get("targets", {})
    for name, item in items.items():
        if name in saved:
            item["before"] = saved[name]["before"]
            continue
        path = root / name
        if item["action"] == "追加":
            if path.exists():
                raise ValueError(f"追加対象が着手前から存在する。{name}")
            item["before"] = None
        elif path.is_file():
            item["before"] = digest(path)
        else:
            raise ValueError(f"更新・削除対象の変更前の現物を確認できない。{name}")
    plan.update(version=version, request=request, targets=items)


def review_areas(scope, phase):
    if phase == scope[-1] or phase == "release":
        return list(AREAS)
    return [area for area, phases in AREAS.items()
            if phase == next((p for p in reversed(scope) if p in phases), None)]


def snapshot_problems(root, work, phase, gate, plan):
    if not plan:
        default = default_record(work)
        return [f"変更前の版を start で登録する。{default}"] if default and (root / default).is_file() else []
    try:
        version, request, rows, _ = read_record(root, plan["record"], work)
        if "version" not in plan:
            raise ValueError(f"変更前の版を start で登録する。{plan['record']}")
        compare_plan(plan, version, request, targets(rows))
        if gate.status != "通過":
            return []
        reviewed = gate.change_review
        if reviewed is None or reviewed["rows"] != {area: rows[area] for area in review_areas(gate.scope, phase)}:
            return [f"変更影響の工程別の確認内容が変わった。{plan['record']} を照合して finish を実行する"]
        return [f"削除済みの対象が再び存在する。{name}" for name in reviewed["absent"] if (root / name).exists()]
    except (OSError, ValueError) as error:
        return [str(error)]


def proof_links(root, value):
    from check_document import MARKDOWN
    notes = []
    links = []
    label = None
    href = ""
    for token in MARKDOWN.parseInline(value)[0].children or []:
        if token.type == "link_open":
            label = []
            href = token.attrGet("href") or ""
        elif token.type == "link_close":
            uri = urlsplit(href)
            if uri.scheme or uri.netloc or uri.query or not uri.path:
                raise ValueError(f"案件内の証跡を指定する。{href}")
            links.append(("".join(label), project_name(root, unquote(uri.path))))
            label = None
        elif token.type in {"text", "code_inline"}:
            (notes if label is None else label).append(token.content)
        elif token.type == "html_inline" and re.fullmatch(r"<br\s*/?>", token.content, re.I):
            notes.append(" ")
        elif token.type == "html_inline":
            raise ValueError("確認結果は表示される本文に記入する。")
    return "".join(notes).strip(), links


def review(root, work, phase, scope, plan):
    """Check this gate's due rows and collect exact reviewed versions for future status checks."""
    version, request, rows, record_hash = read_record(root, plan["record"], work)
    items = targets(rows)
    compare_plan(plan, version, request, items)
    selected = {area: rows[area] for area in review_areas(scope, phase)}
    checked = {"rows": selected, "absent": [], "handoffs": []}
    evidence = {}
    problems = []
    for area, entries in selected.items():
        for name, (action, _, proof) in entries.items():
            if action == "影響なし":
                continue
            try:
                result, links = proof_links(root, proof)
                require(result, "確認結果・証跡")
                if not links:
                    raise ValueError("確認結果に実在する証跡ファイルへのリンクが必要。")
                for _, link in links:
                    if link == plan["record"]:
                        raise ValueError("変更記録と証跡は別の資料を指定する。")
                    evidence[link] = digest(root / link)
                if result == "引継ぎ":
                    key = links[0][0]
                    if (len(links) != 1 or not key or key == work or phase == "release"
                            or any(p in scope for p in AREAS[area])
                            or PHASES.index(AREAS[area][0]) <= PHASES.index(scope[-1])):
                        raise ValueError(f"この工程で更新・照合する。引継ぎ {key}")
                    require(key, "引継ぎ先の作業 ID")
                    checked["handoffs"].append(f"{key} — {name} ({links[0][1]})")
                    continue
                path = root / name
                if action == "削除":
                    if path.exists():
                        raise ValueError("削除予定の対象が存在する。")
                    checked["absent"].append(name)
                else:
                    after = digest(path)
                    if after == plan["targets"][name]["before"]:
                        raise ValueError("着手時の版から未更新。")
                    evidence[name] = after
            except (OSError, ValueError) as error:
                problems.append(f"変更影響 {area} / {name} — {error}")
    if phase == scope[-1]:
        evidence[plan["record"]] = record_hash
    return checked, evidence, problems


def summary(checked):
    if checked and checked["handoffs"]:
        return ["変更全体 未完了（引継ぎあり）", *checked["handoffs"]]
    return []


def distributed_input(root, conn, work, inputs):
    """A previously approved release alone does not establish delivery or the product in scope."""
    if not inputs:
        return False
    from check_document import read_sections, section_rows
    chosen = {(root / path).resolve() for path in inputs}
    for stored, in conn.execute("SELECT value FROM phase_gates WHERE phase='release' AND work_id<>?", (work,)):
        gate = json.loads(stored)
        if gate.get("status") != "通過" or gate.get("publication") != "公開可":
            continue
        for name, version in gate.get("documents", {}).items():
            path = (root / name).resolve()
            if path not in chosen or not path.is_file() or digest(path) != version:
                continue
            for row in section_rows(read_sections(path), "配布・配備の実績（補足）"):
                observed = row.get("実施日時・結果", "")
                proof = row.get("証跡の参照先", "").strip("`")
                saved = gate.get("evidence", {}).get(proof)
                if (saved and (root / proof).is_file() and digest(root / proof) == saved
                        and all(row.get(key, "").strip() for key in ("実施した作業", "配布先・対象環境", "対象版"))
                        and re.search(r"\d{4}[/\-]\d{1,2}[/\-]\d{1,2}", observed)
                        and re.search(r"(?:配布|配備|展開|公開)(?:を)?(?:完了|成功|済み?)", observed)
                        and not re.search(r"未|予定|失敗|保留", observed)):
                    return True
    return False
