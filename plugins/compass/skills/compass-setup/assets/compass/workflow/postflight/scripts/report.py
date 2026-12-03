"""Shared RDC validation for a Codex final message and the terminal report."""

import json
import re
import sys
from pathlib import Path


FRAMEWORK = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(FRAMEWORK / "documents/scripts"))
from issue_log import customer_question, direct_questions, question_subject, read_ledger, reflection_problems
from phase_obligations import compact, subjects
from rdc_dates import display_date_field


FIELDS = {
    "result": "作業結果",
    "verification": "実施した検証と結果",
    "unperformed": "未実施の検証と理由",
    "unknowns": "未確認事項",
    "next_action": "次に推奨する作業",
}
NEXT = FIELDS["next_action"]
NONE = "追加作業なし"
STATUSES = {"完了", "回答", "相談", "確認待ち", "進行中", "保留", "失敗"}
CAN_FINISH = {"完了", "回答", "相談"}
PHASE_NAMES = {
    "investigation": "調査", "requirements-definition": "要件定義", "basic-design": "基本設計",
    "detailed-design": "詳細設計", "implementation": "実装", "unit-testing": "単体試験",
    "integration-testing": "結合試験", "system-testing": "総合試験", "release": "リリース",
}
ISSUE_ID = re.compile(r"(?<![A-Za-z0-9_-])Q-[0-9]+(?![A-Za-z0-9_-])")
WORK_LABEL = re.compile(r"(?:作業\s*ID|--work-id)(?:\s*(?:[：:=]|は)\s*|[ \t　]+)[`*「『]*([^\s`*。、，,;；「」『』]+)", re.I)
DEVELOPER_ACTOR = re.compile(r"(?:開発(?:側|担当者?|責任者|チーム|者)?|(?:設計|実装|システム)(?:側|担当者?|チーム|者)|"
                             r"エンジニア)(?:が|は|で|によ[るり])")
FIELD = re.compile(r"^(?:#{1,6}\s+|[-*+]\s+|\d+[.)]\s+)?(?:\*\*)?(" + "|".join(FIELDS.values())
                   + r")(?:\*\*)?(?=$|[\s：:])[:：\s]*(.*)$")


def project_root(cwd: Path) -> Path | None:
    directory = cwd.resolve()
    for root in (directory, *directory.parents):
        compass = root / ".compass"
        if (compass / "README.md").is_file() and (compass / "workflow/postflight/SKILL.md").is_file():
            return root
        if (root / ".git").exists():
            break
    return None


def read_current(project: Path) -> list[dict]:
    return read_ledger(project / ".compass/records/issue-log.md")[0]


def pending_for_work(rows: list[dict], work_id: str) -> list[dict]:
    return [row for row in rows if row.get("作業 ID") == work_id and row.get("状態") != "完了"]


def remaining_phase(project: Path, work_id: str) -> tuple[str, str] | None:
    return work_state(project, work_id)[1]


def work_state(project: Path, work_id: str, request: str = "", records=None, *, unresolved=None) -> tuple[list[dict], tuple[str, str] | None]:
    return scoped_state(project, {work_id}, set(ISSUE_ID.findall(request)), records, unresolved=unresolved)


def scoped_state(project: Path, works: set[str], named: set[str], records=None, *, unresolved=None) -> tuple[list[dict], tuple[str, str] | None]:
    """Only a named work imports its gates. A named issue imports exactly that row."""
    from gate_snapshot import inspect_work

    rows, history = records if records is not None else read_ledger(project / ".compass/records/issue-log.md")
    issue_ids = named.copy()
    phase = None
    for work in sorted(works):
        remaining, links = inspect_work(project, work, rows, history, unresolved=unresolved if phase is None else None)
        issue_ids.update(links)
        phase = phase or remaining
    pending = []
    events = {e["課題 ID"]: e for e in history if e["操作"] == "決定"}
    for row in rows:
        if row.get("作業 ID") not in works and row["課題 ID"] not in issue_ids:
            continue
        if row["状態"] != "完了":
            pending.append(row)
        elif row.get("確認版", "").strip():
            event = events.get(row["課題 ID"])
            problems = reflection_problems(project, row, decided_target=(event or {}).get("反映先", ""), decision_event=event)
            if problems:
                # Preserve the recorded state. This observation belongs only to the current report.
                pending.append({**row, "反映版の不一致": problems})
    return pending, phase


def phase_action(phase: tuple[str, str], unresolved=()) -> str:
    name, status = phase
    target = f"{PHASE_NAMES[name]}（{name}）"
    if status == "未着手":
        return f"開発側が{target}の着手判定を行う。"
    if status == "保留":
        if unresolved:
            return f"開発側が{target}で「{unresolved[0]}」の決定根拠と成果物の記載を照合する。"
        return f"開発側が{target}の保留理由と現在の証跡を工程ゲートで再判定する。"
    return f"開発側が{target}の成果物を工程の完了条件と照合する。"


def customer_deadline(row: dict) -> str:
    if row.get("共有範囲") == "顧客共有" and row.get("顧客向け回答期限"):
        return display_date_field(" ".join(row["顧客向け回答期限"].split()))
    if row.get("判定工程") and row.get("判定時点"):
        return PHASE_NAMES.get(row["判定工程"], row["判定工程"]) + "の" + row["判定時点"]
    return ""


def deferred(row: dict) -> bool:
    return (row.get("状態") == "確認待ち" and bool(row.get("回答・決定日"))
            and row.get("回答・決定内容", "").startswith("判断保留（"))


def first_followup(row: dict) -> str:
    for line in row.get("次の確認・対応予定（補足）", "").splitlines():
        action = re.split(r"[。；;]", line.strip(), maxsplit=1)[0].strip()
        if action and action not in {"-", "なし", "未定", "未記入"}:
            return action
    return ""


def recommend(row: dict) -> str:
    """Select a single operation using the current decision state."""
    issue = row["課題 ID"]
    state = row["状態"]
    if row.get("反映版の不一致"):
        target = " ".join(row.get("反映先", "").split()) or "対象の成果物"
        return f"開発側が {issue} の反映先「{target}」を現在の資料で再確認する。"
    if deferred(row):
        plan = first_followup(row)
        if plan:
            return f"{issue} の判断保留後の対応として、{plan}。"
        return f"開発側が {issue} の保留理由に応じた次の確認予定を台帳に記録する。"
    owner = " ".join((row.get("決定責任者") or row.get("確認先") or "決定責任者").split())
    customer = row.get("判断区分") == "顧客判断"
    subject = question_subject(row) if customer else " ".join((row.get("確認事項") or "台帳の確認事項").split())
    deadline = customer_deadline(row) if customer else ""
    due = deadline
    if deadline and not deadline.endswith(("までに", "前に")):
        due += "に" if deadline.endswith(("まで", "前")) else "までに"
    if state == "対応待ち":
        target = " ".join(row.get("反映先", "").split())
        if not target or any(word in target for word in ("未定", "未記入", "未反映", "未設定")) or target in ("なし", "-"):
            target = "対象の成果物"
        return f"開発側が {issue} の決定を{target}に反映する。"
    if customer and state in {"未照会", "確認待ち"}:
        return f"{owner}が{due} {issue}「{subject}」に回答する。"
    if state == "確認待ち":
        return f"担当者が {issue}「{subject}」について{owner}からの回答を受領した時点で台帳に記録する。"
    if row.get("判断区分") == "事実確認":
        return f"{owner}が {issue}「{subject}」を資料または実測で確認する。"
    if row.get("判断区分") == "開発判断":
        return f"{owner}が {issue}「{subject}」について開発側の判断を台帳に記録する。"
    return f"担当者が{due} {issue}「{subject}」の判断を{owner}に依頼する。"


def first_pending(rows: list[dict]) -> dict:
    priority = {"対応待ち": 0, "未照会": 1, "確認待ち": 2}
    return min(rows, key=lambda row: (not needs_question(row),
                                      0 if row.get("反映版の不一致") else priority.get(row["状態"], 3)))


def needs_question(row: dict) -> bool:
    return row.get("判断区分") == "顧客判断" and row["状態"] == "未照会"


def visible_lines(text: str):
    fence = ""
    for line in text.splitlines():
        stripped = line.strip()
        marker = re.match(r"^(`{3,}|~{3,})", stripped)
        if marker and not fence:
            fence = marker[1]
        elif fence and re.fullmatch(re.escape(fence[0]) + "{" + str(len(fence)) + ",}", stripped):
            fence = ""
        elif not fence and stripped and not line.startswith(("    ", "\t")) and not stripped.startswith(">"):
            yield stripped


def validate_customer_question(text: str, pending: list[dict], action: str) -> None:
    unasked = [row for row in pending if needs_question(row)]
    if not unasked:
        return
    action_ids = set(ISSUE_ID.findall(action))
    unasked = [row for row in unasked if row["課題 ID"] in action_ids] or unasked
    for line in visible_lines(text):
        ids = set(ISSUE_ID.findall(line))
        for sentence in direct_questions(line):
            for row in unasked:
                if ids and row["課題 ID"] not in ids:
                    continue
                subject = question_subject(row)
                terms = re.findall(r"[一-龯々]{2,}|[ァ-ヺー]{2,}|[A-Za-z0-9]+", ISSUE_ID.sub("", subject))
                if subject in sentence or any(word.casefold() in sentence.casefold() for word in terms):
                    return
    raise ValueError("未照会の顧客判断について、この回答の本文で具体的に質問する。")


def canonical_issue(action: str, pending: list[dict]) -> dict | None:
    return next((row for row in pending if action.rstrip("。") == recommend(row).rstrip("。")), None)


def selected_issue(action: str, pending: list[dict]) -> dict:
    canonical = canonical_issue(action, pending)
    if canonical is not None:
        return canonical
    issues = set(ISSUE_ID.findall(action))
    matches = [row for row in pending if row["課題 ID"] in issues]
    if len(issues) != 1 or len(matches) != 1:
        raise ValueError("今回の未完了課題から一件選び、課題 ID と操作を示す。")
    row = matches[0]
    if row.get("反映版の不一致"):
        if not DEVELOPER_ACTOR.search(action) or not re.search(r"再確認|確認|照合|検証|反映", action):
            raise ValueError("開発側が現在の資料で決定の反映を再確認する操作を示す。")
    elif deferred(row):
        plan = first_followup(row)
        if plan and plan not in action:
            raise ValueError("判断保留の回答がある。記録済みの次の確認・対応予定を示す。")
        if not plan and not ("予定" in action and re.search(r"記録|設定|決め|定め", action)):
            raise ValueError("判断保留の理由に応じた次の確認予定を記録する操作を示す。")
    elif row["状態"] == "対応待ち":
        owner = row.get("決定責任者") or "決定責任者"
        asking = re.search(r"再確認|再照会|再質問|尋ね|問い合わせ|回答を(?:依頼|求め)|"
                           r"(?:顧客|" + re.escape(owner) + r")(?:に|へ).*(?:確認|照会|依頼|質問)", action)
        if asking or not DEVELOPER_ACTOR.search(action) or not re.search(r"反映|適用|更新|改訂|実装|修正|記載", action):
            raise ValueError("回答済みの決定を開発側で成果物に反映する操作を示す。")
    elif row["状態"] == "確認待ち" or needs_question(row):
        if row.get("判断区分") == "顧客判断":
            owner = row.get("決定責任者") or row.get("確認先") or "決定責任者"
            deadline = customer_deadline(row)
            # Ignore grammatical particles around a recorded review date or phase deadline.
            due = re.sub(r"(?:までに?|前に)$", "", deadline).replace("の", "")
            if (not re.search(re.escape(owner) + r"(?:が|は|によ[るり])", action)
                    or (due and due not in action.replace("の", ""))
                    or not re.search(r"選択|選ぶ|決め|決定|確定|回答|返答|承認|判断", action)
                    or re.search(r"再照会|再質問|再確認|回答を(?:依頼|求め|待)|受領した時点", action)):
                raise ValueError("顧客判断は決定責任者が期限までに選択・回答する操作を示す。")
        elif not re.search(r"回答.{0,15}(?:受領|受け|待|記録)|回答期限|回答予定", action):
            raise ValueError("照会済みの課題は回答の受領・予定に沿った操作を示す。")
    elif row.get("判断区分") == "開発判断":
        if not re.search(r"判断|決定|選定", action) or "顧客に" in action:
            raise ValueError("開発側が判断する操作を示す。")
    elif row.get("判断区分") == "事実確認":
        if not re.search(r"確認|検証|計測|測定|照合|調査", action):
            raise ValueError("事実を資料または実測で確認する操作を示す。")
    elif not re.search(r"照会|確認|質問|依頼|尋ね|問い合わせ", action):
        raise ValueError("未照会の課題は決定責任者に判断を依頼する操作を示す。")
    return row


def validate_action(action: str, pending: list[dict], may_finish: bool, phase: tuple[str, str] | None,
                    unresolved=()) -> None:
    # A quoted ledger question can itself contain punctuation or a reference to another issue.
    if not action or len(action.splitlines()) != 1:
        raise ValueError("次に行う操作を一件、一行で記載する。")
    if canonical_issue(action, pending) is not None:
        return
    due_here = unresolved or [question_subject(row) for row in pending if phase and row.get("判定工程") == phase[0]]
    if due_here and re.search(r"(?:後日|後ほど|別途|(?:後工程|次(?:の)?工程|次フェーズ)(?:に|で|へ))"
                              r"(?:改めて|別途)?(?:決定|判断|確定|検討|先送り|持ち越[しす]|引き?継[ぎぐ])"
                              r"(?:する|します|予定)?[。．.]?$", action):
        raise ValueError(f"現在の工程で必要な決定の先送りはできない。対象：{due_here[0]}")
    if re.search(r"[。！？](?=\s*\S)|\s[2-9][.)．]\s", action):
        raise ValueError("次に行う操作を一件、一行で記載する。")
    if action == NONE:
        if pending or not may_finish:
            raise ValueError("今回の範囲に残る操作を具体的に示す。")
        return
    if NONE in action or not any(char.isalpha() for char in action) or re.fullmatch(
        r"[\s。.…ー\-]*(?:(?:特に|特段)?(?:なし|不要)(?:です)?|追加作業(?:は|が)?(?:不要(?:です)?|ありません|ない)|"
        r"後で|後ほど|未定|未確認|保留|未入力|N/?A|TBD|TODO|"
        r"(?:必要に応じて)?(?:確認|対応|検討|継続|実施|作業)(?:する|します)?|作業を続ける|次へ進む)?[\s。.…ー\-]*",
        action, re.I,
    ):
        raise ValueError("次に操作する対象と、担当者が行う具体的な操作を示す。")
    if pending:
        selected_issue(action, pending)
    elif phase and phase[0] not in action and PHASE_NAMES[phase[0]] not in action:
        raise ValueError("次の操作に、今回の工程名と具体的な作業を記載する。")
    elif unresolved:
        text = compact(action)
        if (not any(term in text for topic in unresolved for term in subjects(topic))
                or not re.search(r"決定|確定|登録|反映|照合|検証|修正|質問|回答|記録|記載", action)):
            raise ValueError(f"未確定の項目と解消する操作を具体化する。対象：{unresolved[0]}")


def no_in_scope_gap(value: str) -> bool:
    return value.rstrip("。") == "なし" or (value.startswith(("対象外（", "対象外(", "範囲外（", "範囲外("))
                                     and value.endswith(("）", ")")))


def parse_json(text: str):
    def unique(pairs):
        obj = {}
        for key, value in pairs:
            if key in obj:
                raise ValueError("最終報告の JSON に重複した項目がある。")
            obj[key] = value
        return obj
    try:
        return json.loads(text, object_pairs_hook=unique)
    except json.JSONDecodeError:
        raise ValueError("最終報告の JSON を読み取れなかった。") from None


def validate_report(report: dict, pending: list[dict], phase: tuple[str, str] | None = None, *, unresolved=()) -> None:
    if not isinstance(report, dict) or set(report) != {"status", *FIELDS}:
        raise ValueError("最終報告に必要な項目が揃っていない。")
    for value in report.values():
        if not isinstance(value, str) or not value.strip() or re.search(r"[\x00-\x08\x0b-\x1f\x7f]", value):
            raise ValueError("最終報告の各項目を空でない文字列で記載する。")
        try:
            value.encode("utf-8")
        except UnicodeError:
            raise ValueError("最終報告に UTF-8 で表現できない文字がある。") from None
    if report["status"] not in STATUSES:
        raise ValueError("最終報告の状態を確認できなかった。")
    if any((matched := FIELD.match(line)) and matched[1] == NEXT
           for key in FIELDS if key != "next_action" for line in visible_lines(report[key])):
        raise ValueError("推奨する操作は最終項目だけに一件記載する。")
    if report["status"] == "完了" and (phase or pending):
        raise ValueError("登録された作業範囲に未完了の工程または課題がある。")
    if report["status"] == "完了" and report["next_action"].strip() != NONE:
        raise ValueError("完了した依頼には追加の操作を提案しない。")
    may_finish = (not phase and report["status"] in CAN_FINISH and no_in_scope_gap(report["unperformed"].strip())
                  and no_in_scope_gap(report["unknowns"].strip()))
    validate_customer_question(report["result"] + "\n" + report["unknowns"], pending, report["next_action"])
    validate_action(report["next_action"].strip(), pending, may_finish, phase, unresolved)


def validate_message(text: str, pending: list[dict], phase: tuple[str, str] | None = None, *, unresolved=()) -> str:
    if text.lstrip().startswith("{"):
        report = parse_json(text)
        validate_report(report, pending, phase, unresolved=unresolved)
        return report["next_action"].strip()
    # Codex may attach a machine-readable memory citation after the visible final field.
    text = re.sub(r"\n<oai-mem-citation>\s*<citation_entries>[^<]*</citation_entries>\s*"
                  r"(?:<rollout_ids>[^<]*</rollout_ids>\s*)?</oai-mem-citation>\s*\Z", "", text)
    sections = {}
    current = None
    body = []
    for line in visible_lines(text):
        field = FIELD.match(line)
        if field:
            current, line = field.groups()
            if current in sections:
                raise ValueError("最終報告で同じ項目が重複している。")
            sections[current] = []
        if line:
            (body if current is None else sections[current]).append(line)
    if NEXT not in sections or len(sections[NEXT]) != 1:
        raise ValueError("推奨する次の操作を最終項目に一件記載する。")
    conclusion = (sections.get(FIELDS["result"]) or body or [""])[-1]
    completed_work = re.search(r"(?:作業|実装|修正)(?:が|は|を)?完了(?:した|しました|です|だよ)?[。！!]?\s*$", conclusion)
    if (len(sections) > 1 or completed_work) and (list(sections) != list(FIELDS.values()) or not all(sections.values())):
        raise ValueError("作業結果を報告するときは所定の五項目を順に記載する。")
    action = re.sub(r"^(?:[-*+]\s+|1[.)]\s+)", "", sections[NEXT][0])
    unfinished_status = re.search(r"(?:保留|失敗|(?:確認|回答)待ち|未完了|中断)(?:した|しました|です|だよ|だ)?[。！!]?\s*$", conclusion)
    may_finish = not phase and not unfinished_status and not conclusion.endswith(("?", "？"))
    for key in ("unknowns", "unperformed"):
        if FIELDS[key] in sections:
            may_finish = may_finish and no_in_scope_gap(" ".join(sections[FIELDS[key]]))
    validate_customer_question("\n".join([*body, *sections.get(FIELDS["result"], []),
                                          *sections.get(FIELDS["unknowns"], [])]), pending, action)
    validate_action(action, pending, may_finish, phase, unresolved)
    return action


def render(report: dict) -> str:
    return "\n\n".join(label + "　" + report[key].strip() for key, label in FIELDS.items())
