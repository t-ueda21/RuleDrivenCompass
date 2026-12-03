"""Synchronous Codex Stop handler. Only read data in the consumer project."""

import json
import os
import sys
from pathlib import Path


sys.dont_write_bytecode = True
BUNDLE = Path(__file__).resolve().parents[1] / "skills/compass-setup/assets/compass"
sys.path.insert(0, str(BUNDLE / "workflow/postflight/scripts"))
from report import (
    ISSUE_ID, NEXT, WORK_LABEL, customer_question, first_pending, needs_question, phase_action, project_root,
    recommend, scoped_state, validate_message,
)


def user_request(event: dict) -> str:
    """Use an explicitly identified current turn when Codex supplies one; never guess an older turn."""
    if not event.get("transcript_path") or not event.get("turn_id"):
        return ""
    try:
        with Path(event["transcript_path"]).open("rb") as source:
            size = source.seek(0, 2)
            source.seek(max(size - 2 * 1024 * 1024, 0))
            if source.tell():
                source.readline()
            active = False
            messages = []
            for line in source:
                try:
                    entry = json.loads(line)
                except (ValueError, UnicodeError):
                    continue
                if not isinstance(entry, dict) or not isinstance(entry.get("payload"), dict):
                    continue
                payload = entry["payload"]
                if entry.get("type") == "turn_context" or payload.get("type") == "task_started":
                    active = payload.get("turn_id") == event["turn_id"]
                if active and entry.get("type") == "event_msg" and payload.get("type") == "user_message":
                    if isinstance(payload.get("message"), str):
                        messages.append(payload["message"])
                if (entry.get("type") == "event_msg" and payload.get("type") == "item_completed"
                        and payload.get("turn_id") == event["turn_id"]):
                    item = payload.get("item", {})
                    if isinstance(item, dict) and item.get("type") == "UserMessage":
                        messages.extend(part["text"] for part in item.get("content", [])
                                        if isinstance(part, dict) and part.get("type") == "text"
                                        and isinstance(part.get("text"), str))
            return "\n".join(messages)
    except (OSError, ValueError):
        return ""


def check(event: dict) -> dict:
    if event.get("hook_event_name") != "Stop" or not isinstance(event.get("cwd"), str):
        return {}
    project = project_root(Path(event["cwd"]))
    if project is None:
        return {}
    message = event.get("last_assistant_message")
    if not isinstance(message, str):
        message = ""
    pending = []
    phase = None
    unresolved = []
    try:
        work = os.environ.get("RDC_POSTFLIGHT_WORK_ID")
        if work:
            names = os.environ.get("RDC_POSTFLIGHT_ISSUE_IDS")
            if names is None:
                names = user_request(event) or message
            pending, phase = scoped_state(project, {work}, set(ISSUE_ID.findall(names)), unresolved=unresolved)
        else:
            # An independent consultation needs only the closing field, regardless of other work on disk.
            for source in (user_request(event), message):
                works = set(WORK_LABEL.findall(source))
                issues = set(ISSUE_ID.findall(source))
                if works or issues:
                    pending, phase = scoped_state(project, works, issues, unresolved=unresolved)
                    break
        validate_message(message, pending, phase, unresolved=unresolved)
        return {}
    except (OSError, ValueError) as error:
        detail = str(error) if isinstance(error, ValueError) else "案件の台帳を読み取れなかった。"
    if pending:
        row = first_pending(pending)
        if needs_question(row):
            detail += " 利用者に示す質問例　" + customer_question(row)
        detail += " 台帳上の次の操作は " + json.dumps(recommend(row), ensure_ascii=False) + "。"
    elif phase:
        detail += " 次の工程操作は " + phase_action(phase, unresolved)
    if event.get("stop_hook_active"):
        return {"systemMessage": "RDC の最終報告を確認できなかった。" + detail}
    return {"decision": "block", "reason": (
        "直前の最終報告だけを訂正する。元の作業・ツール・編集・コミット・push を再実行しない。"
        f"直前の回答内容を保ち、最後に「{NEXT}」を一件示す。{detail}"
    )}


if __name__ == "__main__":
    event = json.load(sys.stdin.buffer)
    print(json.dumps(check(event)))
