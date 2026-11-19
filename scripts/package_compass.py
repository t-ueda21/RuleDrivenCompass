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
