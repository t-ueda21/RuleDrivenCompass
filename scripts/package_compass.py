# /// script
# requires-python = ">=3.10"
# dependencies = []
# ///
"""Validate the bundled RDC framework and optionally build its marketplace ZIP."""

import argparse
import io
import json
import os
import subprocess
import sys
from pathlib import Path
from tempfile import NamedTemporaryFile
from zipfile import BadZipFile, ZIP_DEFLATED, ZipFile, ZipInfo


ROOT = Path(__file__).resolve().parents[1]
PLUGIN = ROOT / "plugins" / "compass"
CATALOGS = (".agents/plugins/marketplace.json", ".claude-plugin/marketplace.json")

sys.dont_write_bytecode = True
sys.path.insert(0, str(PLUGIN / "skills" / "compass-setup" / "scripts"))
from setup import FRAMEWORK, TEXT_SUFFIXES, framework_files


def source_files(directory: Path) -> list[Path]:
    paths = subprocess.check_output(
        ["git", "ls-files", "--cached", "--others", "--exclude-standard", "-z", "--",
         directory.relative_to(ROOT).as_posix()],
        cwd=ROOT,
    )
    return sorted({ROOT / os.fsdecode(name) for name in paths.split(b"\0") if name})


def file_bytes(path: Path) -> bytes:
    if path.resolve() != path:
        raise ValueError(f"配布元のリンクを確認する。{path}")
    data = path.read_bytes()
    if path.suffix.lower() in TEXT_SUFFIXES:
        return data.replace(b"\r\n", b"\n")
    return data


def write_file(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    output = NamedTemporaryFile(dir=path.parent, delete=False)
    temporary = Path(output.name)
    try:
        with output:
            output.write(data)
        temporary.chmod(0o644)
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def write_zip(path: Path, files: dict[str, bytes]) -> None:
    buffer = io.BytesIO()
    with ZipFile(buffer, "w") as archive:
        for name, content in sorted(files.items()):
            entry = ZipInfo(name, date_time=(1980, 1, 1, 0, 0, 0))
            entry.create_system = 3
            entry.external_attr = 0o100644 << 16
            archive.writestr(entry, content, compress_type=ZIP_DEFLATED)
    write_file(path, buffer.getvalue())


def check_zip(path: Path, files: dict[str, bytes]) -> None:
    with ZipFile(path) as archive:
        if sorted(archive.namelist()) != sorted(files):
            raise ValueError(f"配布物のファイル一覧が一致しない。{path}")
        for name, expected in files.items():
            if archive.read(name) != expected:
                raise ValueError(f"配布物を再作成する。{name}")


def check_plugin_entries(manifest: dict, files: dict[str, bytes]) -> None:
    hook_ref = manifest.get("extensions", {}).get("com.openai", {}).get("hooks")
    if not isinstance(hook_ref, str) or not hook_ref.startswith("./"):
        raise ValueError("plugin.json の Codex hooks 参照を確認する")
    hook_path = (PLUGIN / hook_ref).resolve()
    if not hook_path.is_relative_to(PLUGIN) or not hook_path.is_file():
        raise ValueError(f"Codex hook 設定が配布元にない。{hook_ref}")
    groups = json.loads(hook_path.read_bytes()).get("hooks", {}).get("Stop", [])
    commands = [hook.get("command", "") for group in groups for hook in group.get("hooks", [])
                if hook.get("type") == "command"]
    if (not any("check_postflight.py" in command for command in commands)
            or not (PLUGIN / "hooks/check_postflight.py").is_file()):
        raise ValueError("Codex Stop hook の報告検査スクリプトを確認する")
    for name in ("documents/scripts/issue_log.py", "documents/scripts/issue_store.py", "documents/scripts/gate_snapshot.py",
                 "workflow/postflight/scripts/report.py", "workflow/postflight/references/report.schema.json",
                 "workflow/scripts/run_codex.py", "documents/scripts/design_files.py", "documents/scripts/excel_figures.py",
                 "documents/scripts/excel_provenance.py", "documents/scripts/change_control.py",
                 "documents/scripts/phase_obligations.py", "documents/scripts/decision_contents.py", "documents/phase-decisions.md",
                 "workflow/change-control/SKILL.md", "workflow/change-control/references/change-impact-template.md",
                 "documents/scripts/readiness.py", "documents/scripts/defect_tracking.py", "documents/scripts/rdc_dates.py",
                 "documents/scripts/acceptance.py", "documents/scripts/test_preparation.py",
                 "documents/templates/unit-testing-defect-log.md", "documents/templates/integration-testing-defect-log.md",
                 "documents/templates/system-testing-defect-log.md",
                 "workflow/phase/detailed-design/references/database-design-template.md",
                 "workflow/phase/unit-testing/unit-defects/SKILL.md",
                 "workflow/phase/integration-testing/integration-defects/SKILL.md",
                 "workflow/phase/system-testing/system-defects/SKILL.md"):
        if name not in files:
            raise ValueError(f"ワークフローの配布対象がない。{name}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="共通ファイルとプラグインの版を確認する。--dist 併用時は既存の ZIP も照合する")
    parser.add_argument("--dist", action="store_true", help="配布可能なマーケットプレイス ZIP を dist/ に作成する")
    args = parser.parse_args()
    try:
        files = framework_files(path for path in source_files(FRAMEWORK) if path.exists() or path.is_symlink())
        manifest = json.loads((PLUGIN / "plugin.json").read_bytes())
        version = manifest["version"]
        claude = json.loads((PLUGIN / ".claude-plugin/plugin.json").read_bytes())
        if (manifest["name"], version) != (claude["name"], claude["version"]):
            raise ValueError("Codex と Claude Code のプラグイン名・版が一致しない")
        check_plugin_entries(manifest, files)
        print(f"RDC {version} の共通ファイル {len(files)} 件を確認")

        if args.dist:
            paths = {ROOT / name for name in (*CATALOGS, "README.md")}
            paths.update(path for path in source_files(PLUGIN) if path.is_file() and not path.is_relative_to(FRAMEWORK))
            package = {path.relative_to(ROOT).as_posix(): file_bytes(path) for path in paths}
            package.update({(FRAMEWORK / name).relative_to(ROOT).as_posix(): data for name, data in files.items()})
            dist = ROOT / "dist" / f"rule-driven-compass-{version}.zip"
            if not args.check:
                write_zip(dist, package)
            check_zip(dist, package)
            print(dist)
    except (OSError, ValueError, BadZipFile, subprocess.CalledProcessError) as error:
        print(error, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
