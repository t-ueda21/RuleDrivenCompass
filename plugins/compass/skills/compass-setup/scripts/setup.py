# /// script
# requires-python = ">=3.10"
# dependencies = []
# ///
"""Install RDC's shared files into one project."""

import argparse
import codecs
import hashlib
import os
import re
import sqlite3
import sys
import tempfile
from collections.abc import Iterable
from contextlib import closing
from pathlib import Path
from stat import S_IMODE


FRAMEWORK = Path(__file__).resolve().parents[1] / "assets" / "compass"
TEXT_SUFFIXES = {".md", ".py", ".json", ".yaml", ".yml"}
BEGIN = "<!-- COMPASS-PLUGIN:START -->"
END = "<!-- COMPASS-PLUGIN:END -->"
# Only the unmodified, formerly distributed blank template can be retired on upgrade.
OLD_DEFECT_TEMPLATE_SHA256 = "ac7b7357548dea8234b5622f15a9d5dfe2d4721eb4f96c2e8a7bf68a04dbd19a"
# Retire only unchanged copies of formerly distributed Excel assets.
RETIRED_EXCEL_FILES = {
    "documents/excel-export.md": {
        "0557da54d476d5b29a83666ab14d24c6497ba8521545028bc9738d83be677a38",
        "76f3416f8e022e92c603fdfa7640815f4ee77a9826574aa4001f8f1315fe126d",
        "c333bc6598f84e1f45e3da7cca91a052d743b1fb7d9d29af6567cd304d05104f",
        "b46c79eb5aac703d32ebf0f1ce3ca001233c841d795a25801ff1c7674780c441",
    },
    "documents/excel-sheets.md": {
        "b8656848662702162475abe29925248b0851c21d72be255e05d59842a119d20a",
        "e223e7a0b6f0618276d54a7498efbbc0ff0550eed842d935fa65fdca15e2981e",
        "7ebdd4cd14397bf22ae642dbb1fd06b1c62ab783e6d1494a2d69d74d6eaa32f2",
        "e517b5a56ab0084ad6b2e05040b17be37130ca3563f4c024120e41b5cb890614",
        "5dd7a563a0119e12bebf9f809666e68e9df6e25d281e33631955c58ed555169b",
    },
    "documents/scripts/export_excel.py": {
        "4a4d964c6fd5464783f460fc9bec6d3cbc60a50a29427ba5127c2a6de9306c19",
        "99c4ef9dbc55c8fa7946bc68c23d3ca1f81d0538b5546d620d2de7404dc966b2",
        "907b71a5848dff81a57e5618630c9c5848ecfb59b5f03a02990b36f5e7bef977",
        "e5d3987552def68a660e479f9a2f5bc4ce9438f776287077cdb0422e93633279",
    },
    "documents/scripts/excel_figures.py": {
        "08b698ede011678ccdf7a48e72a66dafd0451418c8936c1409a25d0e32be5c38",
        "94c79ae6371325aa3c2ac9bebc62326488e4a6a39d88d0a0b05145d3218facd1",
        "4c38c3480cacce2c592af85b224e7807f769aad873e8b9c886f3ab89d260ecdc",
    },
    "documents/scripts/excel_provenance.py": {
        "9e88284a97f02894b4675703c3f3ab0a4bb77e6f7fb3d16b7d5b40362ca03c19",
    },
    "workflow/phase/investigation/references/cost-estimate.xlsx": {
        "b2b337906dd6f773e144d413c8d8c93762b7dcab891697f80a054ce50c6e76c9",
        "1afd0634950e2211654b5f7cb526b99fc6904d277e31f1aab36791d5603b976f",
        "76ee1034a94a4beb61c944fe5711e115a0ca12996b34eb3f10390767788cac27",
    },
}
INSTRUCTION = (
    "依頼ごとに、作業を開始する前に必ず [`.compass/README.md`](.compass/README.md) を読み、"
    "案内されたワークフローの README と該当する Skill を参照する。"
    "回答・文書作成/修正のいずれの場合も、和語を使用せず、熟語とカタカナ語で書く。余計な言い回しや独特な表現・比喩を避け、結論から先に簡潔に短くまとめる。既存文書の文体を模倣しないで、本指示を優先する。指示を受けた時は、**例え理解できている内容だとしても、必ず確認の質問をしてから作業を始める**。"
)


def append_lines(text: str, block: str, newline: str) -> str:
    if text and not text.endswith(newline):
        text += newline
    if text and not text.endswith(newline * 2):
        text += newline
    return text + block + newline


def has_claude_import(text: str, directive: str) -> bool:
    # Claude skips imports shown in fenced examples and inline code.
    visible = re.sub(r"(?ms)^ {0,3}(`{3,}|~{3,})[^\n]*\n.*?(?:^ {0,3}\1[ \t]*\r?$|\Z)", " ", text)
    visible = re.sub(r"(`+)[\s\S]*?\1", " ", visible)
    spellings = (directive, directive.replace("@./", "@", 1))
    return any(re.search(r"(?<!\S)" + re.escape(item) + r"(?=\s|$)", visible) for item in spellings)


def instruction_bytes(original: bytes, *, claude_import: str = "") -> bytes:
    bom, encoding = b"", "utf-8"
    for marker, codec in (
        (codecs.BOM_UTF8, "utf-8"), (codecs.BOM_UTF16_LE, "utf-16-le"),
        (codecs.BOM_UTF16_BE, "utf-16-be"),
    ):
        if original.startswith(marker):
            bom, encoding = marker, codec
            break
    text = original[len(bom):].decode(encoding)
    newline = "\r\n" if "\r\n" in text else "\n"
    block = claude_import or newline.join((BEGIN, INSTRUCTION, END))
    if BEGIN in text or END in text:
        if text.count(BEGIN) != 1 or text.count(END) != 1 or text.index(BEGIN) > text.index(END):
            raise ValueError("指示ファイル内の既存の Compass マーカーを確認する")
        before, after = text[:text.index(BEGIN)], text[text.index(END) + len(END):]
        if claude_import and has_claude_import(before + newline + after, claude_import):
            block = ""
        text = before + block + after
    elif claude_import:
        if not has_claude_import(text, claude_import):
            text = append_lines(text, block, newline)
    elif INSTRUCTION not in text:
        text = append_lines(text, block, newline)
    return bom + text.encode(encoding)


def framework_files(sources: Iterable[Path]) -> dict[str, bytes]:
    """Read the common files used by both the installer and the marketplace packager."""
    if FRAMEWORK.resolve() != FRAMEWORK:
        raise ValueError(f"配布元のリンクを確認する。{FRAMEWORK}")
    files = {}
    for source in sorted(sources):
        if source.resolve() != source:
            raise ValueError(f"配布元のリンクを確認する。{source}")
        if source.is_dir():
            continue
        relative = source.relative_to(FRAMEWORK)
        name = relative.as_posix()
        if not source.is_file() or "\\" in name or ":" in name:
            raise ValueError(f"配布ファイル名を確認する。{name}")
        if relative.parts[0].casefold() == "records" and name != "records/README.md":
            raise ValueError(f"案件記録が配布物に含まれている。{name}")
        if "__pycache__" in relative.parts or source.suffix.lower() in {".pyc", ".pyo"}:
            continue
        data = source.read_bytes()
        files[name] = data.replace(b"\r\n", b"\n") if source.suffix.lower() in TEXT_SUFFIXES else data
    if "README.md" not in files or "workflow/README.md" not in files:
        raise ValueError("配布物の README を確認する")
    return files


def project_files(root: Path) -> dict[Path, bytes]:
    destination = root / ".compass"
    files = {}
    for name, data in framework_files(FRAMEWORK.rglob("*")).items():
        path = destination / name
        if path.resolve() != path or path in files:
            raise ValueError(f"配布先がリンクまたは重複している。{path}")
        files[path] = data
    return files


def read_existing(path: Path) -> bytes | None:
    try:
        return path.read_bytes()
    except FileNotFoundError:
        return None


def write_atomic(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    mode = S_IMODE(path.stat().st_mode) if path.exists() else 0o644
    temporary = tempfile.NamedTemporaryFile(dir=path.parent, delete=False)
    name = Path(temporary.name)
    try:
        with temporary:
            temporary.write(data)
        name.chmod(mode)
        name.replace(path)
    finally:
        name.unlink(missing_ok=True)


def install(root: Path, update: bool) -> tuple[int, int]:
    files = project_files(root)
    changes: dict[Path, tuple[bytes | None, bytes | None]] = {}
    conflicts = []
    for path, data in files.items():
        original = read_existing(path)
        if original == data:
            continue
        if original is not None:
            if path.suffix.lower() in TEXT_SUFFIXES and original.replace(b"\r\n", b"\n") == data:
                continue
            if not update:
                conflicts.append(str(path.relative_to(root)))
                continue
        changes[path] = (original, data)
    if conflicts:
        raise ValueError("配布版と内容が異なる。更新する場合は --update を指定する。\n" + "\n".join(conflicts))

    if update:
        legacy = root / ".compass/documents/templates/defect-log.md"
        if legacy.resolve() == legacy and legacy.is_file():
            data = legacy.read_bytes()
            if hashlib.sha256(data.replace(b"\r\n", b"\n")).hexdigest() == OLD_DEFECT_TEMPLATE_SHA256:
                changes[legacy] = (data, None)

        for name, fingerprints in RETIRED_EXCEL_FILES.items():
            path = root / ".compass" / name
            if path in files or path.resolve() != path or not path.is_file():
                continue
            data = path.read_bytes()
            raw = data.replace(b"\r\n", b"\n") if path.suffix in TEXT_SUFFIXES else data
            if hashlib.sha256(raw).hexdigest() in fingerprints:
                changes[path] = (data, None)

    agents = (root / "AGENTS.md").resolve()
    instructions = {agents: ""}
    for name in ("CLAUDE.md", ".claude/CLAUDE.md", "CLAUDE.local.md"):
        candidate = root / name
        if candidate.is_file():
            path = candidate.resolve()
            if path != agents:
                instructions[path] = "@../AGENTS.md" if candidate.parent != root else "@./AGENTS.md"
            break
    for path, import_line in instructions.items():
        if not path.is_relative_to(root) or path.is_relative_to(root / ".compass"):
            raise ValueError(f"プロジェクトの指示ファイルのリンク先を確認する。{path}")
        original = read_existing(path)
        data = instruction_bytes(original or b"", claude_import=import_line)
        if data != original:
            changes[path] = (original, data)

    # Check all destinations before writing. Publish instructions after the framework files.
    applied = []
    try:
        for path, (original, data) in changes.items():
            if read_existing(path) != original:
                raise ValueError(f"セットアップ中に変更された。{path}")
            if data is None:
                path.unlink()
            else:
                write_atomic(path, data)
            applied.append(path)
    except (OSError, ValueError):
        for path in reversed(applied):
            original, data = changes[path]
            if read_existing(path) == data:
                if original is None:
                    path.unlink()
                else:
                    write_atomic(path, original)
        raise
    return len(files), len(changes)


def main() -> int:
    parser = argparse.ArgumentParser(description="指定プロジェクトにRDCをセットアップする。")
    parser.add_argument("--project", type=Path, default=Path.cwd(), help="導入先のプロジェクトルート")
    parser.add_argument("--update", action="store_true", help="同名の共通ファイルを配布版に更新する")
    args = parser.parse_args()
    try:
        root = args.project.resolve(strict=True)
        if not root.is_dir():
            raise ValueError(f"プロジェクトのディレクトリを指定する。{root}")
        # Codex and Claude Code may initialize the same project at the same time.
        key = hashlib.sha256(os.fsencode(os.path.normcase(str(root)))).hexdigest()
        lock = Path(tempfile.gettempdir()) / f"rdc-setup-{key}.lock"
        with closing(sqlite3.connect(lock, timeout=30)) as guard:
            guard.execute("BEGIN IMMEDIATE")
            count, changed = install(root, args.update)
        print(f"{root} に共通ファイル {count} 件を配置。今回の変更 {changed} 件。参照先 .compass/README.md")
    except (OSError, ValueError, sqlite3.Error) as error:
        print(error, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(errors="backslashreplace")
    sys.exit(main())
