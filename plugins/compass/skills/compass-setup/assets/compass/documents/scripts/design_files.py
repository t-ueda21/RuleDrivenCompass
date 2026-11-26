"""Local design artifacts shared by the phase checker and Excel exporter."""

import hashlib
import re
from dataclasses import dataclass
from html import unescape
from io import BytesIO
from pathlib import Path, PureWindowsPath
from urllib.parse import unquote, urlsplit

from markdown_it import MarkdownIt


MARKDOWN = MarkdownIt("commonmark").enable("table")
FLOW, ER, SEQUENCE = "業務・システムフロー図", "概念・論理ER図", "シーケンス図"
BASIC = "基本設計図の適用（必須）"
FUNCTIONS = "機能別の実装仕様（必須）"
DATABASE = "DB設計の適用（必須）"
DB_TEMPLATE = Path(__file__).resolve().parents[2] / "workflow/phase/detailed-design/references/database-design-template.md"
MERMAID = {".mmd", ".mermaid"}
RASTER = {".png", ".jpg", ".jpeg"}
BARE_DIAGRAM = re.compile(
    r"^(?:(?:flowchart|graph)[ \t]+(?:TD|TB|BT|LR|RL)|sequenceDiagram|erDiagram|classDiagram(?:-v2)?|"
    r"stateDiagram(?:-v2)?|requirementDiagram|mindmap|timeline|gantt|journey|gitGraph|quadrantChart|"
    r"block(?:-beta)?|architecture(?:-beta)?|packet(?:-beta)?|kanban|xychart(?:-beta)?|sankey-beta|"
    r"radar-beta|C4(?:Context|Container|Component|Dynamic|Deployment)|zenuml)(?=[;\r\n])", re.MULTILINE
)
HTML_DIAGRAM = re.compile(
    r"""<(?P<tag>pre|div|code)\b[^>]*?\bclass\s*=\s*(?:"[^"]*\bmermaid\b[^"]*"|'[^']*\bmermaid\b[^']*'|mermaid\b)[^>]*>""",
    re.IGNORECASE,
)


def destinations(value: str) -> list[str]:
    tokens = MARKDOWN.parseInline(value)[0].children or []
    links = [token.attrGet("src" if token.type == "image" else "href") for token in tokens
             if token.type in {"image", "link_open"}]
    return list(dict.fromkeys(links or [value.strip().strip("`<>")]))


def local_path(owner: Path, reference: str) -> Path:
    uri = urlsplit(reference)
    name = unquote(uri.path)
    if uri.scheme or uri.netloc or uri.query or Path(name).is_absolute() or PureWindowsPath(name).drive:
        raise ValueError(f"{owner.name} の図・付表は案件内の相対パスで指定する。{reference}")
    owner = owner.resolve()
    root = next((p for p in owner.parents if (p / ".compass/README.md").is_file() or (p / ".git").exists()), owner.parent)
    target = (owner.parent / name).resolve() if name else owner
    if not target.is_relative_to(root) or not target.is_file():
        raise ValueError(f"案件内の参照資料が見つからない。{reference}")
    return target


def bare_mermaid(source: str) -> bool:
    content = "\n".join(line.rstrip() for line in source.strip().splitlines()
                        if not line.lstrip().startswith("%%"))
    if content.startswith("---\n") and "\n---\n" in content[3:]:
        content = content.split("\n---\n", 1)[1].lstrip()
    return bool(BARE_DIAGRAM.match(content) or
                re.match(r"^(?:flowchart|graph)[ \t]+(?:TD|TB|BT|LR|RL)[ \t]+\S+.*(?:--|==|-\.)", content))


def html_diagram(source: str) -> tuple[str, str, str] | None:
    opening = HTML_DIAGRAM.search(source)
    if not opening:
        return None
    following = source[opening.end():]
    closing = re.search(rf"</{opening['tag']}\s*>", following, flags=re.IGNORECASE)
    if not closing:
        raise ValueError("Mermaid 要素に終了タグがない。")
    body = re.sub(r"^<code\b[^>]*>(.*?)</code>\s*$", r"\1", following[:closing.start()].strip(),
                  flags=re.DOTALL | re.IGNORECASE)
    before, after = source[:opening.start()], following[closing.end():]
    if opening["tag"].lower() == "code" and before.strip().lower() == "<pre>" and after.strip().lower() == "</pre>":
        before, after = "", ""
    return before, unescape(body), after


def mermaid_source(token) -> str | None:
    if token.type == "code_block":
        if bare_mermaid(token.content):
            return token.content
        # A pasted, tab-indented fence is parsed as a literal code block by CommonMark.
        nested = MARKDOWN.parse(token.content)
        return mermaid_source(nested[0]) if len(nested) == 1 and nested[0].type == "fence" else None
    if token.type != "fence":
        return None
    info = token.info.strip().casefold()
    if not info and bare_mermaid(token.content):
        return token.content
    if info.startswith("{") and info.endswith("}"):
        return token.content if ".mermaid" in info[1:-1].split() else None
    return token.content if info.split(maxsplit=1)[:1] == ["mermaid"] else None


def anchored_mermaid(source: str, anchor: str) -> str:
    """Read one Mermaid fence inside the specified real Markdown heading."""
    target = unquote(anchor).casefold()
    tokens = MARKDOWN.parse(source)
    contents = []
    level = 0
    matches = 0
    for i, token in enumerate(tokens):
        if token.type == "heading_open":
            n = int(token.tag[1:])
            if level and n <= level:
                level = 0
            heading = tokens[i + 1].content.strip().casefold().replace(" ", "-")
            if heading == target:
                level = n
                matches += 1
        if level:
            diagram = mermaid_source(token)
            if token.type == "inline" and bare_mermaid(token.content):
                diagram = token.content
            if token.type == "html_block":
                rest = token.content
                while element := html_diagram(rest):
                    _, body, rest = element
                    contents.append(body)
            if diagram is not None:
                contents.append(diagram)
    if matches != 1 or len(contents) != 1:
        raise ValueError(f"見出し #{anchor} の Mermaid 図を1つに特定できない。")
    return contents[0]


@dataclass(frozen=True)
class Figure:
    path: Path
    content: bytes
    suffix: str
    digest: str


def read_figure(owner: Path, reference: str, kind: str = "") -> Figure:
    path = local_path(owner, reference)
    raw = path.read_bytes()
    suffix = path.suffix.lower()
    checksum = hashlib.sha256(raw).hexdigest()
    if suffix in {".md", ".markdown"} and urlsplit(reference).fragment:
        raw = anchored_mermaid(raw.decode("utf-8-sig"), urlsplit(reference).fragment).encode()
        suffix = ".mmd"
    if suffix in MERMAID:
        source = raw.decode("utf-8-sig")
        lines = [line.strip() for line in source.splitlines() if line.strip() and not line.strip().startswith("%%")]
        if lines[:1] == ["---"] and "---" in lines[1:]:
            lines = lines[lines.index("---", 1) + 1:]
        if not lines:
            raise ValueError(f"図が空欄。{reference}")
        diagram = re.split(r"[;\s]", lines[0], maxsplit=1)[0]
        allowed = {FLOW: {"flowchart", "graph"}, ER: {"erDiagram"}, SEQUENCE: {"sequenceDiagram"},
                   "データモデル図": {"erDiagram", "classDiagram"}}
        if kind in allowed and diagram not in allowed[kind]:
            raise ValueError(f"{kind}の記法を確認する。{reference} ({diagram})")
        body = "\n".join(lines)
        message = (r"(?m)(?:^|;)[ \t]*[\w.$-]+?[ \t]*(?:<<-{1,2}>>|-{1,2}(?:>{1,2}|[x)]))"
                   r"[ \t]*[+-]?[ \t]*[\w.$-]+[ \t]*:[ \t]*[^\s;]")
        if kind == SEQUENCE and not re.search(message, body):
            raise ValueError(f"シーケンス図に呼び出しとメッセージを記録する。{reference}")
        if kind == FLOW and not re.search(r"(?:--|==|-\.)", body):
            raise ValueError(f"フローチャートに処理の流れを記録する。{reference}")
        if kind in {ER, "データモデル図"} and not re.search(r"--|\.\.|\{[^{}]*\S[^{}]*\}", body):
            raise ValueError(f"ER図に関係または属性を記録する。{reference}")
    elif suffix in RASTER:
        from PIL import Image
        try:
            with Image.open(BytesIO(raw)) as image:
                if image.format != ("PNG" if suffix == ".png" else "JPEG"):
                    raise ValueError(f"画像の拡張子と形式が一致しない。{reference}")
                image.verify()
            with Image.open(BytesIO(raw)) as image:
                image.load()
        except (OSError, SyntaxError, Image.DecompressionBombError) as exc:
            raise ValueError(f"画像の内容を読み取れない。{reference}") from exc
    else:
        raise ValueError(f"図には画像（PNG/JPEG）、Mermaid 原本、または Mermaid の見出しを指定する。{reference}")
    return Figure(path, raw, suffix, checksum)


def annex_from_row(owner: Path, row: dict[str, str]) -> Path:
    refs = destinations(row.get("DB設計付表（該当時）", ""))
    if len(refs) != 1 or not refs[0]:
        raise ValueError("DB設計付表の Markdown ファイルを1件指定する。")
    path = local_path(owner, refs[0])
    if path == owner.resolve() or path.suffix.lower() not in {".md", ".markdown"} or urlsplit(refs[0]).fragment:
        raise ValueError(f"独立したDB設計付表の Markdown ファイルを指定する。{refs[0]}")
    return path
