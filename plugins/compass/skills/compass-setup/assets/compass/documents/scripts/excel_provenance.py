"""Verify the inputs and saved contents of an RDC-generated Excel document."""

import hashlib
import json
from pathlib import Path
import re
from xml.etree import ElementTree
from zipfile import BadZipFile, ZipFile


PROPERTY = "RDC.Export"
FORMAT = 1
SEAL = b"RDC.Export/1 "
HASH = re.compile(r"[a-f0-9]{64}")


class MissingWorkbookProvenance(ValueError):
    """The XLSX has neither the private RDC document property nor the package seal."""


def path_id(path: Path) -> str:
    return hashlib.sha256(path.as_posix().encode()).hexdigest()


def document_properties(root: Path, source: Path, versions: dict[Path, str]) -> dict[str, str]:
    files = {}
    directories = set()
    for path, digest in versions.items():
        relative = path.relative_to(root)
        files[path_id(relative)] = digest
        directories.update(path_id(p) for p in relative.parents if p.parts)
    record = json.dumps({"format": FORMAT, "source": path_id(source.relative_to(root)),
                         "directories": sorted(directories), "files": files}, sort_keys=True, separators=(",", ":"))
    # Excel's msoPropertyTypeString is limited to 255 characters.
    chunks = [record[i:i + 240] for i in range(0, len(record), 240)]
    return {PROPERTY: str(len(chunks)), **{f"{PROPERTY}.{i}": part for i, part in enumerate(chunks)}}


def package_digest(book: ZipFile) -> bytes:
    """Hash uncompressed OPC parts, including the input manifest. ZIP timestamps may vary."""
    digest = hashlib.sha256()
    members = sorted(book.infolist(), key=lambda item: item.filename)
    if len({item.filename for item in members}) != len(members):
        raise ValueError("Excel のパッケージに同名の部品がある。")
    for item in members:
        digest.update(item.filename.encode() + b"\0" + str(item.file_size).encode() + b"\0")
        with book.open(item) as stream:
            for chunk in iter(lambda: stream.read(1 << 20), b""):
                digest.update(chunk)
    return digest.hexdigest().encode()


def seal_workbook(path: Path):
    with ZipFile(path, "a") as book:
        book.comment = SEAL + package_digest(book)


def input_record(book: ZipFile) -> dict:
    if "xl/workbook.xml" not in book.namelist():
        raise ValueError("Excelブックの構造を確認できない。")
    properties = {}
    if "docProps/custom.xml" in book.namelist():
        custom = ElementTree.fromstring(book.read("docProps/custom.xml"))
        for prop in custom:
            name = prop.get("name", "")
            if name == PROPERTY or name.startswith(PROPERTY + "."):
                if name in properties:
                    raise ValueError("Excelの出力版情報が重複している。")
                properties[name] = "".join(prop.itertext())
    if not properties and not book.comment.startswith(b"RDC.Export/"):
        raise MissingWorkbookProvenance("RDCの出力版情報がない。元文書からExcelを再出力する。")
    count = properties.pop(PROPERTY, "")
    if count != str(len(properties)):
        raise ValueError("Excelの出力版情報が変更された。")
    record = json.loads("".join(properties[f"{PROPERTY}.{i}"] for i in range(len(properties))))
    if record["format"] != FORMAT:
        raise ValueError("Excelの出力形式の版が異なる。")
    return record


def matching_workbook_inputs(workbook: Path, versions: dict[str, str]) -> list[str]:
    """Identify affected books cheaply. Completion uses workbook_sources for full verification."""
    try:
        with ZipFile(workbook) as book:
            files = input_record(book)["files"]
            return [name for name, digest in versions.items() if files.get(path_id(Path(name))) == digest]
    except (OSError, ValueError, BadZipFile, ElementTree.ParseError, KeyError, TypeError, AttributeError, RuntimeError):
        return []


def workbook_sources(root: Path, workbook: Path, source: Path) -> dict[str, str]:
    """Return verified project-relative inputs. No absolute paths or filenames are stored in the workbook."""
    root = root.resolve()
    workbook = root / workbook
    source = (root / source).resolve()
    try:
        with ZipFile(workbook) as book:
            record = input_record(book)
            if book.comment != SEAL + package_digest(book):
                raise ValueError("生成時のExcelと内容または出力版が異なる。元文書から再出力する。")
        if not source.is_relative_to(root) or record["source"] != path_id(source.relative_to(root)):
            raise ValueError("Excelの生成元文書または出力版が一致しない。")
        files = record["files"]
        directories = set(record["directories"])
        if record["source"] not in files or not all(HASH.fullmatch(s) for s in (*directories, *files, *files.values())):
            raise ValueError("Excelの入力版情報を読み取れない。")
        # Resolve opaque path identifiers one directory at a time. Only open declared inputs.
        pending = [root]
        found = {}
        while pending:
            for path in pending.pop().iterdir():
                relative = path.relative_to(root)
                identifier = path_id(relative)
                if identifier not in files and identifier not in directories:
                    continue
                if path.resolve() != path:
                    raise ValueError(f"生成元の参照先が変更された。{relative}")
                if identifier in directories:
                    pending.append(path)
                else:
                    if hashlib.sha256(path.read_bytes()).hexdigest() != files[identifier]:
                        raise ValueError(f"生成後に原資料が変更された。{relative} を反映してExcelを再出力する。")
                    found[relative.as_posix()] = files[identifier]
        if len(found) != len(files):
            raise ValueError("Excel生成時の原資料が見つからない。")
        return found
    except (OSError, BadZipFile, ElementTree.ParseError, KeyError, TypeError, AttributeError, RuntimeError) as error:
        raise ValueError(f"Excelの出力版を照合できない。{error}") from error
