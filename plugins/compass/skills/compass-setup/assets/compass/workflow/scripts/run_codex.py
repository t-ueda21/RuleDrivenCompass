# /// script
# requires-python = ">=3.10"
# dependencies = []
# ///
"""Codex を一度実行し、検証した最終報告を端末に表示する。"""

import argparse
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory


sys.dont_write_bytecode = True
POSTFLIGHT = Path(__file__).resolve().parents[1] / "postflight"
sys.path.insert(0, str(POSTFLIGHT / "scripts"))
from report import (
    ISSUE_ID, customer_question, first_pending, needs_question, parse_json, phase_action, project_root, recommend,
    render, selected_issue, validate_report, work_state,
)


def codex_command() -> list[str]:
    path = shutil.which("codex")
    if os.name == "nt":
        # Invoke npm installations through Node. A batch shim would let cmd.exe reinterpret arguments.
        if path and Path(path).suffix.lower() in {".cmd", ".bat", ".ps1"}:
            launcher = Path(path).parent / "node_modules/@openai/codex/bin/codex.js"
            node = shutil.which("node.exe")
            if launcher.is_file() and node:
                return [node, str(launcher)]
        path = shutil.which("codex.exe")
    if not path:
        raise FileNotFoundError("Codex CLI")
    return [path]


def failure(result: str, verification: str, unknown: str, action: str) -> int:
    print(render({"result": result, "verification": verification, "unperformed": "依頼の完了確認を実施できなかった。",
                  "unknowns": unknown, "next_action": action}))
    return 1


class ReportArgumentParser(argparse.ArgumentParser):
    def error(self, message):
        raise ValueError(message)


def main(argv=None) -> int:
    parser = ReportArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--project", type=Path, default=Path.cwd(), help="対象の RDC プロジェクト")
    parser.add_argument("--work-id", required=True, help="今回の作業 ID")
    parser.add_argument("--model", help="Codex CLI で使用するモデル")
    parser.add_argument("--sandbox", choices=["read-only", "workspace-write", "danger-full-access"], help="Codex の実行権限")
    parser.add_argument("prompt", help="依頼文。長文は - を指定し UTF-8 の標準入力から渡す")
    try:
        args = parser.parse_args(argv)
    except ValueError:
        return failure("Codex の起動前に引数のエラーを検出した。", "実行引数の形式を確認した。",
                       "対象の作業 ID と依頼文", "run_codex.py --help で作業 ID と依頼文の指定方法を確認する。")
    work = args.work_id.strip()
    if not work or any(ord(char) < 32 for char in work):
        return failure("作業 ID を確認できなかった。", "入力値を確認した。", "対象の作業範囲", "今回の案件の作業 ID を指定する。")
    project = project_root(args.project)
    if project is None:
        return failure("対象の RDC プロジェクトが見つからなかった。", "導入先の共通ファイルを確認した。",
                       "案件の保存先", "RDC を導入済みのプロジェクトを --project で指定する。")
    try:
        request = sys.stdin.buffer.read().decode("utf-8-sig") if args.prompt == "-" else args.prompt
        if not request.strip():
            raise ValueError
    except (OSError, ValueError):
        return failure("依頼文を読み取れなかった。", "依頼文の入力を確認した。", "今回の依頼内容",
                       "今回の依頼文を空でない UTF-8 テキストで指定する。")
    try:
        unresolved = []
        pending, phase = work_state(project, work, request, unresolved=unresolved)
        context = f"未完了課題 {len(pending)} 件。"
        if pending:
            context += "台帳に基づく次の操作の候補 " + json.dumps([recommend(row) for row in pending], ensure_ascii=False)
            unasked = [customer_question(row) for row in pending if needs_question(row)]
            if unasked:
                context += " 未照会の顧客判断はresultで利用者に直接質問する。 " + json.dumps(unasked, ensure_ascii=False)
        context += " 次の工程操作 " + phase_action(phase, unresolved) if phase else " 未完了工程の登録なし。"
    except (OSError, ValueError):
        context = "開始時点の案件台帳を読み取れなかった。"
    prompt = (f"作業 ID　{work}\n依頼を一度実施し、最終応答は RDC の報告スキーマで返す。"
              "result に依頼への回答を含める。以下は実行前にRDCが照合したデータ。"
              "作業後の台帳はRDCが再照合する。入力だけで完結する質問には、その入力に基づいて回答する。"
              "未実施の検証と未確認事項に該当がなければ「なし」。報告を修正する際は元の操作を再実行しない。"
              "\n\n開始時点の記録\n" + context + "\n\n依頼文\n" + request)
    schema = POSTFLIGHT / "references/report.schema.json"
    try:
        command = codex_command()
        with TemporaryDirectory(prefix="rdc-postflight-") as directory:
            output = Path(directory) / "final.json"
            command += ["exec", "--output-schema", str(schema), "--output-last-message", str(output)]
            if args.model:
                command += [f"--model={args.model}"]
            if args.sandbox:
                command += [f"--sandbox={args.sandbox}"]
            result = subprocess.run([*command, "-"], input=prompt.encode("utf-8"), cwd=project,
                                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                    env={**os.environ, "RDC_POSTFLIGHT_WORK_ID": work,
                                         "RDC_POSTFLIGHT_ISSUE_IDS": " ".join(sorted(set(ISSUE_ID.findall(request))))})
            if result.returncode:
                return failure(f"Codex CLI が終了コード {result.returncode} で終了した。",
                               "終了状態を確認した。", "停止前に実施された操作と成果物",
                               f"作業 ID {work} の既存の差分と実行記録を照合する。")
            try:
                raw = output.read_text(encoding="utf-8-sig")
            except (OSError, UnicodeError):
                raw = ""
    except OSError:
        return failure("Codex CLI の実行環境を起動できなかった。", "起動エラーを確認した。", "Codex CLI の利用可否",
                       "実行環境で codex --version を確認する。")
    try:
        unresolved = []
        pending, phase = work_state(project, work, request, unresolved=unresolved)
    except (OSError, ValueError) as error:
        return failure("案件の台帳を確認できず、作業の完了を判定できなかった。", f"対象の台帳の照合結果　{error}",
                       "今回の課題・工程の状態", f"作業 ID {work} の台帳の該当箇所を確認する。")
    try:
        report = parse_json(raw)
        validate_report(report, pending, phase, unresolved=unresolved)
    except (ValueError, RecursionError) as error:
        action = f"作業 ID {work} の既存の差分・実行記録から最終報告を作成する。"
        unknown = "元の依頼の達成状況"
        if pending:
            row = first_pending(pending)
            action = recommend(row)
            if needs_question(row):
                unknown += "。\n" + customer_question(row)
        elif phase:
            action = phase_action(phase, unresolved)
        return failure("Codex の実行後、最終報告を確定できなかった。", f"最終報告の検証結果　{error}",
                       unknown, action)
    if pending:
        report["next_action"] = recommend(selected_issue(report["next_action"].strip(), pending))
    print(render(report))
    return int(report["status"] == "失敗")


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="backslashreplace")
    sys.exit(main())
