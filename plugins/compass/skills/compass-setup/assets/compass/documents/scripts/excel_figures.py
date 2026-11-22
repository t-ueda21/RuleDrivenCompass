"""Render local Markdown design figures and reserve enough worksheet rows for them."""

import json
import os
import shutil
import subprocess
from dataclasses import dataclass
from functools import cached_property, lru_cache
from io import BytesIO
from math import ceil
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import unquote, urlsplit

from design_files import MERMAID, RASTER, destinations, read_figure


@dataclass(frozen=True)
class FigureBlock:
    caption: str
    data: bytes
    scale: float = 1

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


def mermaid_command() -> list[str]:
    configured = os.environ.get("RDC_MERMAID_CLI")
    program = configured or shutil.which("mmdc")
    if not program:
        raise ValueError("Mermaid の描画には mmdc が必要。ローカルの @mermaid-js/mermaid-cli を設定するか、確認済みのPNGを参照する。")
    path = Path(program).expanduser().resolve()
    if path.suffix.lower() in {".cmd", ".bat", ".ps1"}:
        # npm's global and project-local shims; run Node with an argument array on Windows.
        for prefix in (path.parent / "node_modules", path.parent.parent):
            package = prefix / "@mermaid-js/mermaid-cli"
            manifest = package / "package.json"
            if manifest.is_file():
                entry = json.loads(manifest.read_bytes())["bin"]["mmdc"]
                path = (package / entry).resolve()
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


@lru_cache(maxsize=16)
def render_mermaid(source: bytes) -> bytes:
    executable = mermaid_command()
    with TemporaryDirectory(prefix="rdc-mermaid-") as directory:
        root = Path(directory)
        (root / "diagram.mmd").write_bytes(source)
        config = {"securityLevel": "strict", "theme": "base",
                  "fontFamily": "Yu Gothic, Noto Sans CJK JP, sans-serif",
                  "themeVariables": {"fontSize": "18px", "primaryColor": "#e4f1ef",
                                     "primaryTextColor": "#173039", "primaryBorderColor": "#316961",
                                     "lineColor": "#405a60", "textColor": "#173039"}}
        (root / "style.json").write_text(json.dumps(config), encoding="utf-8")
        browser = {"args": ["--disable-background-networking", "--proxy-server=http://127.0.0.1:0",
                            "--proxy-bypass-list=<-loopback>"]}
        (root / "browser.json").write_text(json.dumps(browser), encoding="utf-8")
        try:
            run = subprocess.run([*executable, "-i", "diagram.mmd", "-o", "diagram.png", "-s", "1.5",
                                  "-b", "white", "-c", "style.json", "-p", "browser.json", "-q"],
                                 cwd=root, stdin=subprocess.DEVNULL, capture_output=True, timeout=75)
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise ValueError(f"ローカルの Mermaid 描画環境を確認する。{exc}") from exc
        if run.returncode or not (root / "diagram.png").is_file():
            detail = (run.stderr or run.stdout).decode("utf-8", errors="replace").strip()[:500]
            raise ValueError(f"Mermaid を描画できない。記法と Chromium の設定を確認する。{detail}")
        return (root / "diagram.png").read_bytes()


def figures_for(owner: Path, node, caption: str = "", *, declared: str | None = None, kind: str = ""):
    """Draw explicit local images and the declared references of a design figure cell."""
    if declared is not None:
        refs = {ref: "" for ref in destinations(declared) if ref}
    else:
        refs = {}
        for child in node.walk():
            if child.type == "image":
                ref = child.attrGet("src") or ""
                uri = urlsplit(ref)
                if not uri.scheme and not uri.netloc and Path(unquote(uri.path)).suffix.lower() in RASTER | MERMAID:
                    refs[ref] = child.content
    assets = [(ref, alt, read_figure(owner, ref, kind)) for ref, alt in refs.items()]
    rendered = {a.path.with_suffix("") for _, _, a in assets if a.suffix in RASTER}
    for ref, alt, asset in assets:
        label = "　".join(filter(None, (caption, alt or ref)))
        if asset.suffix in MERMAID:
            if asset.path.with_suffix("") not in rendered:
                yield FigureBlock(label, render_mermaid(asset.content), 1.5)
        else:
            yield FigureBlock(label, asset.content)


def place_image(sheet, row: int, block: FigureBlock) -> int:
    from openpyxl.drawing.image import Image

    image = Image(BytesIO(block.data))
    image.width, image.height = block.display_size
    sheet.add_image(image, f"A{row}")
    remaining = max(15, ceil(image.height * .75) + 6)
    while remaining > 0:
        height = min(360, remaining)
        sheet.row_dimensions[row].height = height
        remaining -= height
        row += 1
    return row + 1


def set_figure_print_area(sheet, widths: list[int], last_image_row: int) -> None:
    """Include the drawing extents even when the last occupied cells precede its edges."""
    from openpyxl.utils import get_column_letter

    pixel_width = sum(widths) * 7
    sheet.print_area = f"A1:{get_column_letter(len(widths))}{max(sheet.max_row, last_image_row)}"
    sheet.page_setup.orientation = "landscape"
    sheet.page_margins.left = sheet.page_margins.right = 0.35
    sheet.page_margins.top = sheet.page_margins.bottom = 0.45
    sheet.page_margins.header = sheet.page_margins.footer = 0.2
    margin_inches = sheet.page_margins.left + sheet.page_margins.right
    a4_printable_pixels = (297 / 25.4 - margin_inches) * 96
    sheet.page_setup.paperSize = sheet.PAPERSIZE_A4 if pixel_width <= a4_printable_pixels else sheet.PAPERSIZE_A3
    sheet.sheet_properties.pageSetUpPr.fitToPage = False
    sheet.page_setup.scale = 100
