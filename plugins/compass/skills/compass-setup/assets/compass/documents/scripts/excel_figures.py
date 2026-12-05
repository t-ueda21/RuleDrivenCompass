"""Render local Markdown design figures and reserve enough worksheet rows for them."""

import json
import os
import re
import shutil
import subprocess
from dataclasses import dataclass
from functools import cached_property, lru_cache
from hashlib import sha256
from io import BytesIO
from math import ceil
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import unquote, urlsplit

from design_files import (BARE_DIAGRAM, MARKDOWN, MERMAID, RASTER, anchored_mermaid, bare_mermaid, destinations,
                          html_diagram, local_path, mermaid_source, read_figure)
BREAKS_OR_QUOTED = re.compile(r"""("(?:\\.|[^"\\])*")|(<br\s*/?>)""", re.IGNORECASE)


@dataclass(frozen=True)
class FigureBlock:
    caption: str
    data: bytes
    scale: float = 1
    key: object = None

    @cached_property
    def display_size(self) -> tuple[int, int]:
        from PIL import Image

        try:
            with Image.open(BytesIO(self.data)) as raster:
                width, height = raster.size
                raster.verify()
        except (ValueError, OSError, SyntaxError) as exc:
            raise ValueError(f"表示できない図。{self.caption} — {exc}") from exc
        return max(1, round(width / self.scale)), max(1, round(height / self.scale))


def npm_entry(modules: Path) -> Path | None:
    package = modules / "@mermaid-js/mermaid-cli"
    manifest = package / "package.json"
    if manifest.is_file():
        entry = json.loads(manifest.read_bytes()).get("bin")
        name = entry.get("mmdc") if isinstance(entry, dict) else entry
        if isinstance(name, str) and (package / name).is_file():
            return (package / name).resolve()
    return None


def mermaid_command() -> list[str]:
    program = os.environ.get("RDC_MERMAID_CLI") or shutil.which("mmdc")
    if not program:
        cwd = Path.cwd()
        roots = [cwd, next((p for p in cwd.parents if (p / ".compass/README.md").is_file()), cwd),
                 Path(__file__).resolve().parents[3], Path.home() / ".cache/rdc/mermaid"]
        program = next((entry for root in roots if (entry := npm_entry(root / "node_modules"))), None)
    if not program:
        raise ValueError("Mermaid CLI が必要。案件で npm install --save-dev @mermaid-js/mermaid-cli を実行して再出力する。"
                         "確認済みPNGがある場合は同じ欄に同名の原本とPNGを明示する。")
    path = Path(program).expanduser().resolve()
    if path.suffix.lower() in {".cmd", ".bat", ".ps1"}:
        # npm's global and project-local shims; run Node with an argument array on Windows.
        for prefix in (path.parent / "node_modules", path.parent.parent):
            entry = npm_entry(prefix)
            if entry:
                path = entry
                break
        else:
            raise ValueError("Mermaid CLI の JavaScript エントリを RDC_MERMAID_CLI に指定する。")
    if not path.is_file():
        raise ValueError(f"Mermaid CLI の実行ファイルが見つからない。{path}")
    if path.suffix.lower() in {".js", ".mjs", ".cjs"}:
        node = shutil.which("node")
        if not node:
            raise ValueError("Mermaid CLI の実行には Node.js が必要。")
        return [node, str(path)]
    return [str(path)]


def chromium_executable() -> str | None:
    configured = os.environ.get("PUPPETEER_EXECUTABLE_PATH")
    if configured:
        if not Path(configured).is_file():
            raise ValueError(f"Chromium の実行ファイルが見つからない。{configured}")
        return configured
    for name in ("google-chrome", "chromium", "chromium-browser", "microsoft-edge"):
        path = shutil.which(name)
        if path:
            return path
    candidates = [Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")]
    for variable in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA"):
        if directory := os.environ.get(variable):
            candidates.extend([Path(directory) / "Google/Chrome/Application/chrome.exe",
                               Path(directory) / "Microsoft/Edge/Application/msedge.exe"])
    return next((str(path) for path in candidates if path.is_file()), None)


@lru_cache(maxsize=16)
def render_mermaid(source: bytes) -> bytes:
    executable = mermaid_command()
    with TemporaryDirectory(prefix="rdc-mermaid-") as directory:
        root = Path(directory)
        (root / "diagram.mmd").write_bytes(source)
        config = {"securityLevel": "strict", "theme": "base", "markdownAutoWrap": False,
                  "fontFamily": "Meiryo, Yu Gothic, Noto Sans CJK JP, sans-serif",
                  # Native SVG text measures Japanese labels at their actual width and respects explicit line breaks.
                  "flowchart": {"useMaxWidth": False, "htmlLabels": False, "nodeSpacing": 32, "rankSpacing": 34},
                  "sequence": {"useMaxWidth": False},
                  "er": {"useMaxWidth": False},
                  "themeVariables": {"fontSize": "18px", "primaryColor": "#e4f1ef",
                                     "fontFamily": "Meiryo, Yu Gothic, Noto Sans CJK JP, sans-serif",
                                     "primaryTextColor": "#173039", "primaryBorderColor": "#316961",
                                     "lineColor": "#405a60", "textColor": "#173039"}}
        (root / "style.json").write_text(json.dumps(config), encoding="utf-8")
        browser = {"args": ["--disable-background-networking", "--proxy-server=http://127.0.0.1:0",
                            "--proxy-bypass-list=<-loopback>"]}
        if executable_path := chromium_executable():
            browser["executablePath"] = executable_path
        (root / "browser.json").write_text(json.dumps(browser), encoding="utf-8")
        try:
            run = subprocess.run([*executable, "-i", "diagram.mmd", "-o", "diagram.png", "-s", "1.5",
                                  "-b", "white", "-c", "style.json", "-p", "browser.json", "-q"],
                                 cwd=root, stdin=subprocess.DEVNULL, capture_output=True, timeout=75)
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise ValueError(f"ローカルの Mermaid 描画環境を確認する。{exc}") from exc
        if run.returncode or not (root / "diagram.png").is_file():
            detail = (run.stderr or run.stdout).decode("utf-8", errors="replace").strip()[:650]
            raise ValueError(f"Mermaid を描画できない。記法と Chromium の設定を確認する。{detail}")
        return (root / "diagram.png").read_bytes()


def mermaid_block(source: bytes, caption: str) -> FigureBlock:
    content = "\n".join(line for line in source.decode("utf-8-sig").splitlines()
                        if line.strip() and not line.lstrip().startswith("%%")).strip()
    if content.startswith("---\n") and "\n---\n" in content[3:]:
        content = content.split("\n---\n", 1)[1].strip()
    header = BARE_DIAGRAM.match(content + "\n")
    if not content or header and not content[header.end():].strip(" \n\t;"):
        raise ValueError(f"{caption} の Mermaid 図が空欄。")
    key = sha256(source.replace(b"\r\n", b"\n").strip()).digest()
    return FigureBlock(caption, render_mermaid(source), 1.5, ("mermaid", key))


def literal_figures(value: str, caption: str) -> list[str | FigureBlock]:
    """Extract diagrams pasted in prose, HTML, or Markdown table/ledger cells. Preserve surrounding text."""
    if not any(mark in value for mark in ("~~~", "\x60\x60\x60", "<", "\n", ";", "--")):
        return []
    if value.strip().startswith("\x60"):
        children = MARKDOWN.parseInline(value.strip())[0].children or []
        if len(children) == 1 and children[0].type == "code_inline" and bare_mermaid(children[0].content):
            return [mermaid_block(children[0].content.encode(), caption)]
    text = BREAKS_OR_QUOTED.sub(lambda m: m[1] or "\n", value)
    if element := html_diagram(text):
        before, body, tail = element
        return [before, mermaid_block(body.encode(), caption),
                *(literal_figures(tail, caption) or [tail])]
    lines = text.splitlines(keepends=True)
    pieces = []
    offset = 0
    for token in MARKDOWN.parse(text):
        if token.type not in {"code_block", "fence", "paragraph_open"} or not token.map:
            continue
        start, end = token.map
        if start < offset:
            continue
        if token.type == "paragraph_open":
            # A CommonMark soft break can connect a prose introduction and an unlabelled diagram.
            diagram = None
            for line in range(start, end):
                candidate = "".join(lines[line:end])
                if bare_mermaid(candidate):
                    start, diagram = line, candidate
                    break
        else:
            diagram = mermaid_source(token)
        if diagram is not None:
            pieces.extend(["".join(lines[offset:start]), mermaid_block(diagram.encode(), caption)])
            offset = end
    if pieces:
        pieces.append("".join(lines[offset:]))
    return pieces


def figure_refs(owner: Path, node, declared: str | None, diagram_column: bool):
    refs = {}
    raster_links = {}
    for child in node.walk():
        if child.type not in {"link", "image"}:
            continue
        ref = child.attrGet("src" if child.type == "image" else "href") or ""
        uri = urlsplit(ref)
        suffix = Path(unquote(uri.path)).suffix.lower()
        label = "".join(n.content for n in child.walk() if n.type in {"text", "code_inline"})
        if (child.type == "image" or declared is not None or suffix in MERMAID or
                (diagram_column and uri.fragment and (not uri.path or suffix in {".md", ".markdown"}))):
            refs[ref] = label
        elif uri.fragment and not uri.scheme and not uri.netloc and (not uri.path or suffix in {".md", ".markdown"}):
            try:
                anchored_mermaid(local_path(owner, ref).read_text(encoding="utf-8-sig"), uri.fragment)
            except (OSError, ValueError):
                continue  # Ordinary links to Markdown headings remain references in the text.
            refs[ref] = label
        elif suffix in RASTER and not uri.scheme and not uri.netloc:
            raster_links[ref] = label
    if not refs:
        if declared is not None:
            refs = {r: "" for r in destinations(declared) if r}
        elif node.type in {"td", "paragraph", "root"}:
            content = "".join(child.content for child in node.walk() if child.type in {"text", "code_inline"}).strip()
            if content and Path(content).suffix.lower() in MERMAID and (node.type == "td" or not any(c.isspace() for c in content)):
                refs[content] = ""
    # A normal reference to a raster becomes a drawing only when explicitly paired with its Mermaid file.
    stems = {Path(unquote(urlsplit(ref).path)).with_suffix("") for ref in refs
             if Path(unquote(urlsplit(ref).path)).suffix.lower() in MERMAID}
    refs.update({ref: alt for ref, alt in raster_links.items()
                 if Path(unquote(urlsplit(ref).path)).with_suffix("") in stems})
    return refs


def figures_for(owner: Path, node, caption: str = "", *, declared: str | None = None,
                kind: str = "", diagram_column: bool = False, versions=None):
    refs = figure_refs(owner, node, declared, diagram_column)
    if declared is not None and not refs:
        raise ValueError(f"{caption} の図の参照先が空欄。")
    assets = [(ref, label, read_figure(owner, ref, kind)) for ref, label in refs.items()]
    rasters = {a.path.with_suffix("") for _, _, a in assets if a.suffix in RASTER}
    for ref, alt, asset in assets:
        if versions is not None:
            if versions.setdefault(asset.path, asset.digest) != asset.digest:
                raise ValueError(f"出力中に図の原資料が変更された。{asset.path.name} を確認して再出力する。")
        label = "　".join(dict.fromkeys(filter(None, (caption, alt or unquote(urlsplit(ref).fragment) or asset.path.stem))))
        if asset.suffix in MERMAID:
            if asset.path.suffix.lower() not in MERMAID or asset.path.with_suffix("") not in rasters:
                yield mermaid_block(asset.content, label)
        else:
            yield FigureBlock(label, asset.content, key=("image", asset.path))


def place_image(sheet, row: int, block: FigureBlock, *, frame_columns: int = 0, frame_color: str = "0072BC") -> int:
    from openpyxl.drawing.image import Image

    image = Image(BytesIO(block.data))
    image.width, image.height = block.display_size
    first_row = row
    inset = 12 if frame_columns else 0
    if inset:
        from openpyxl.drawing.spreadsheet_drawing import AnchorMarker, OneCellAnchor
        from openpyxl.drawing.xdr import XDRPositiveSize2D
        from openpyxl.utils.units import pixels_to_EMU

        origin = AnchorMarker(col=0, row=row - 1, colOff=pixels_to_EMU(inset), rowOff=pixels_to_EMU(inset))
        size = XDRPositiveSize2D(cx=pixels_to_EMU(image.width), cy=pixels_to_EMU(image.height))
        sheet.add_image(image, OneCellAnchor(_from=origin, ext=size))
    else:
        sheet.add_image(image, f"A{row}")
    remaining = max(15, ceil((image.height + 2 * inset) * .75) + 6)
    while remaining > 0:
        height = min(360, remaining)
        sheet.row_dimensions[row].height = height
        remaining -= height
        row += 1
    if frame_columns:
        from openpyxl.styles import Border, Side

        edge = Side(style="medium", color=frame_color)
        for line in range(first_row, row):
            for col in range(1, frame_columns + 1):
                if line in {first_row, row - 1} or col in {1, frame_columns}:
                    sheet.cell(line, col).border = Border(
                        left=edge if col == 1 else None,
                        right=edge if col == frame_columns else None,
                        top=edge if line == first_row else None,
                        bottom=edge if line == row - 1 else None,
                    )
    return row + 1


def set_figure_print_area(sheet, widths: list[int], figures: list[tuple[int, int]]) -> None:
    """Keep a caption and its drawing on the same printed page, including the right and bottom edges."""
    from openpyxl.utils import get_column_letter
    from openpyxl.worksheet.pagebreak import Break

    pixel_width = sum(widths) * 7
    last_row = max(sheet.max_row, figures[-1][1])
    sheet.print_area = f"A1:{get_column_letter(len(widths))}{last_row}"
    sheet.page_setup.orientation = "landscape"
    sheet.page_margins.left = sheet.page_margins.right = 0.35
    sheet.page_margins.top = sheet.page_margins.bottom = 0.45
    sheet.page_margins.header = sheet.page_margins.footer = 0.2
    heights = [0] + [sheet.row_dimensions[r].height or 15 for r in range(1, last_row + 1)]
    groups = {start: sum(heights[start:end + 1]) for start, end in figures}
    # Keep a one-figure sheet and its surrounding explanation together when A3 accommodates both at 100%.
    total = sum(heights)
    needed_height = total if len(figures) == 1 and total <= (297 / 25.4 - 0.9) * 72 else max(groups.values())
    a4 = pixel_width <= (297 / 25.4 - 0.7) * 96 and needed_height <= (210 / 25.4 - 0.9) * 72
    paper_width, paper_height = (297, 210) if a4 else (420, 297)
    printable_width = (paper_width / 25.4 - 0.7) * 96
    printable_height = (paper_height / 25.4 - 0.9) * 72
    sheet.page_setup.paperSize = sheet.PAPERSIZE_A4 if a4 else sheet.PAPERSIZE_A3
    sheet.sheet_properties.pageSetUpPr.fitToPage = False
    scale = max(10, int(100 * min(1, printable_width / pixel_width, printable_height / max(groups.values()))))
    sheet.page_setup.scale = scale
    space = printable_height * 100 / scale
    occupied = 0
    for row, height in enumerate(heights[1:], 1):
        if occupied and occupied + groups.get(row, height) > space:
            sheet.row_breaks.append(Break(id=row - 1))
            occupied = 0
        occupied += height
