"""Review decisions required by the submitted documents and their registered inputs."""

import hashlib
import json
import re
import unicodedata
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from decision_contents import decode_text
from urllib.parse import unquote, urlsplit

from issue_log import ISSUE_ID, LEDGER, PHASES, cells


NAMES = dict(zip(PHASES, ("調査", "要件定義", "基本設計", "詳細設計", "実装", "単体試験", "結合試験", "総合試験", "リリース")))
ORDERS = {"production": PHASES, "poc": ("requirements-definition", "implementation", "system-testing"),
          "independent": ("investigation", "release")}
CURRENT = ("本工程", "当工程", "現工程", "当該工程", "今回の工程", "この工程", "本フェーズ", "当フェーズ")
NEXT = ("次工程", "次の工程", "次フェーズ", "次のフェーズ", "後続工程", "後工程")
PHASE = re.compile("|".join((*NAMES.values(), *NAMES, *CURRENT, *NEXT)))
ENTRY = re.compile(r"(?:着手|開始|進入|移行)(?:の)?(?:前|まで)")
AT_PHASE = re.compile(rf"(?P<phase>{PHASE.pattern})"
                      + r"(?:工程|フェーズ|書)?(?:の)?(?:レビュー|(?:着手|開始|完了|終了)(?:時点|時|前|まで)?)?"
                        r"(?:時点|時)?(?:までに|まで|において|にて|に|で|へ|中に)(?:は)?[、,\s]*")
ACTION = re.compile(r"(?:確定|決定|判断|定義|具体化|明確化|選定|承認|合意|確認|検証|実測|評価|実施|解決|反映|策定|明記|記載|規定)"
                    r"(?:する(?:こと|予定)?|してください|が必要|が必須|を予定|予定|(?=$|[、,（(]))"
                    r"|決め(?:る|たい|てください)|引[き]?継[ぐぎ]|持ち越[すし]")
NAMED = re.compile(rf"(?P<phase>{PHASE.pattern})(?:工程|フェーズ)?(?:の|における)?(?:必須(?:の)?)?"
                   r"(?:決定|確定|判断|確認)(?:事項|対象)(?:は|[:：])[、,\s]*(.+)$")
VERIFICATION = re.compile(r"検証|実測|評価|実施|確認")
OPEN = r"(?:未確定|未決定|未決|未定|未解決|未確認|要確認|回答待ち|確認待ち|判断待ち|決定待ち|保留(?:中)?|TBD|TODO)"
DEFER = (r"(?:(?:後で|後日|別途|後ほど)(?:改めて)?(?:確定|決定|検討|確認|判断|対応)(?:する|予定)?"
         r"|(?:次回|後日|後続工程|次工程|後工程)(?:に|へ)(?:引[き継]*継[ぐぎ]|持ち越[すし]|先送[りる]))")
OPEN_END = re.compile(r"(?:については|について|[はがを=＝:：])\s*(?:現時点では|まだ)?(?P<state>" + OPEN + "|" + DEFER
                      + r")(?:とする|のまま|です|である|の予定)?(?:[（(].*?[）)])?[。．.]?$", re.I)
OPEN_PREFIX = re.compile(r"^(?:未確定事項|未決事項|確認待ち|要確認|保留事項|TODO|TBD)\s*[:：]\s*(.+)$", re.I)
TICKET_OR_SPEC = re.compile(r"(?<![A-Za-z0-9_.-])[A-Z][A-Z0-9]*(?:-[A-Z][A-Z0-9]*)*-[0-9]+(?:-[A-Z0-9]+)*(?![A-Za-z0-9_.-])")
IGNORED_HEADING = re.compile(r"(?:変更|改訂|更新|修正|操作|判断|決定|実行)履歴|^(?:履歴|過去の|経緯|引用|旧仕様|変更前|記入例|使用例|入力例|"
                             r"実行例|文例|会話例|事例|サンプル|例(?:$|[（(:：])|試験ケース|テストケース|実行結果|試験データ|"
                             r"examples?\b|samples?\b|history\b|changelog\b)", re.I)
IGNORED_LINE = re.compile(r"^(?:(?:例(?:えば|示)?|(?:入力|記入|使用|実行)例|サンプル|従来の記載|旧版|以前の記述|過去の記録)\s*[:：　 ]|"
                          r"(?:過去|当時|従来|旧版)(?:は|の記録では|の仕様では))")
PRODUCT = re.compile(r"(?:ステータス|状態(?:名|値|表示)?|表示(?:文言|値|名)|ラベル|コード値|ボタン|注文状況|予約状況|申請状況)$")
TEXT = {".md", ".markdown", ".mdown", ".mkd", ".txt", ".text", ".rst"}
SUBJECT_HEADERS = ("確定対象", "確認事項", "未確認事項", "確認が必要な内容", "未決事項", "対象", "項目")
LINK = re.compile(r"\[([^\]]*)\]\(\s*(?:<([^<>]+)>|([^\s)]+))(?:\s+[\"'][^\"']*[\"'])?\s*\)")
SOURCE_SECTION = re.compile(r"参照資料|関連資料|入力資料|上流資料|根拠資料|要求の情報源|要件との対応|対応する(?:仕様|要件|設計)")
SOURCE_FIELD = re.compile(r"(?:関連|入力|上流|参照|根拠)資料|要求元・資料|(?:要件|仕様|基本設計|詳細設計|設計書|対象の版).*参照先")


@dataclass(frozen=True)
class Obligation:
    source: str
    line: int
    subject: str
    phase: str
    point: str
    references: tuple[str, ...]
    tickets: tuple[str, ...]
    bound: tuple[str, ...] = ()

    @property
    def identity(self) -> tuple:
        # Line numbers can move during an ordinary revision.
        return self.source, self.subject, self.phase, self.point, self.references

    @classmethod
    def restore(cls, record: dict) -> "Obligation":
        return cls(**{**record, "references": tuple(record["references"]), "tickets": tuple(record["tickets"]),
                      "bound": tuple(record.get("bound", ()))})


@dataclass
class Passage:
    number: int
    text: str
    context: str
    fields: dict[str, str]
    links: tuple[str, ...]
    source_fields: tuple[str, ...]


def visible(line: str) -> str:
    """Keep labels and inline identifiers. Examples inside code/quotes are data."""
    line = LINK.sub(r"\1", line)
    line = re.sub(r"(`+)(.*?)\1", lambda m: m[2] if TICKET_OR_SPEC.fullmatch(m[2]) else " ", line)
    line = re.sub(r"「[^」]*」|『[^』]*』|“[^”]*”|\"[^\"]*\"", " ", line)
    if "<" in line:
        from gate_snapshot import InlineHTMLText
        html = InlineHTMLText()
        html.feed(line)
        line = "".join(html.parts)
    return line.replace("**", "").strip()


def links_in(line: str) -> tuple[str, ...]:
    return tuple(match[2] or match[3] for match in LINK.finditer(line))


def named_source(path: Path, part: Passage, value: str, root: Path, cache: dict) -> set[Path]:
    """Resolve a formal book and definition ID only in the referring document's directory."""
    titles = {**{name + "書": key for key, name in NAMES.items() if key not in {"investigation", "implementation"}},
              "調査報告書": "investigation", "実装記録": "implementation"}
    label = visible(value)
    field = next((key for key, text in part.fields.items() if text == label), "")
    if field in {"内容", "値", "記録"}:
        field = next(iter(part.fields.values()), "")
    books = [title for title in titles if title in label or title in field]
    wanted = {key for key in TICKET_OR_SPEC.findall(label) if not ISSUE_ID.fullmatch(key)}
    if len(books) != 1 or not wanted:
        return set()
    title = books[0]
    names = {title + ".md", titles[title] + ".md"}
    if title == "要件定義書":
        names.add("requirements.md")
    matching = set()
    for name in names:
        candidate = (path.parent / name).resolve()
        if candidate == path or candidate.parent != path.parent or not candidate.is_relative_to(root) or not candidate.is_file():
            continue
        if candidate not in cache:
            raw = candidate.read_bytes()
            content = decode_text(raw)
            ids = set()
            # A standard book has one title; version history, examples and quoted IDs are not definitions.
            trimmed = re.sub(r"<!--.*?(?:-->|\Z)", "", content, flags=re.S).lstrip()
            heading = re.match(r"^#\s+([^\r\n]+)", trimmed)
            candidate_title = heading[1].strip().rstrip("#").strip() if heading else ""
            if candidate_title == title:
                content = re.sub(r"^(#{1,6}\s+)[^\n]*履歴[^\n]*$", r"\1変更履歴", content, flags=re.M)
                roles = {"基本設計書": ("契約 ID", "品質要件 ID"), "詳細設計書": ("仕様 ID", "機能 ID"),
                         "要件定義書": ("要件 ID", "条件 ID")}.get(title, ("ID", "項目 ID", "ケース ID", "実行 ID"))
                # The case definitions supply IDs here even though their inputs are literal data for obligation review.
                if titles[title].endswith("-testing"):
                    content = re.sub(r"^(##\s+)(?:試験ケース|実行結果)(?=（必須）\s*$)", r"\1試験項目の定義", content, flags=re.M)
                for declaration in passages(content):
                    if declaration.fields:
                        column, first = next(iter(declaration.fields.items()))
                        if column.split("・", 1)[0] not in roles:
                            continue
                        item = TICKET_OR_SPEC.match(first)
                    else:
                        item = TICKET_OR_SPEC.match(declaration.text)
                        if item and not re.match(r"\s*[:：]\s*\S", declaration.text[item.end():]):
                            continue
                    if item:
                        ids.add(item[0])
            cache[candidate] = raw, candidate_title, ids
        _, actual_title, definitions = cache[candidate]
        if actual_title == title and wanted <= definitions:
            matching.add(candidate)
    return matching


def referenced_inputs(root: Path, documents: Iterable[str]) -> tuple[dict[str, str], list[str]]:
    """Fingerprint only local documents named in normative source sections or fields."""
    root = root.resolve()
    seeds = {(root / name).resolve() for name in documents}
    queue = list(seeds)
    seen, versions, problems = set(), {}, []
    candidates_by_path = {}
    while queue:
        path = queue.pop()
        if path in seen or path.suffix.lower() not in TEXT or path == root / LEDGER:
            continue
        seen.add(path)
        try:
            data = candidates_by_path[path][0] if path in candidates_by_path else path.read_bytes()
            content = decode_text(data)
        except (OSError, UnicodeError) as exc:
            problems.append(f"{path} の入力資料を読み取れない。{exc}")
            continue
        if path not in seeds:
            versions[path.relative_to(root).as_posix()] = hashlib.sha256(data).hexdigest()
        for part in passages(content):
            for value in part.source_fields:
                links = links_in(value)
                plain = value.strip().strip("`").strip()
                if not links and not re.fullmatch(r"[^#\n<>［］\[\]]+\.(?:md|markdown|mdown|mkd|txt|text|rst)(?:#\S+)?", plain, re.I):
                    try:
                        matches = named_source(path, part, value, root, candidates_by_path)
                        if len(matches) > 1:
                            registered = matches & seeds
                            if len(registered) == 1:
                                matches = registered
                            else:
                                choices = "、".join(sorted(p.relative_to(root).as_posix() for p in matches))
                                raise ValueError(f"定義を持つ資料が複数ある。参照先に案件内のパスを明記する。{choices}")
                        queue.extend(matches - seen)
                    except (OSError, UnicodeError, RuntimeError, ValueError) as exc:
                        problems.append(f"{path.name}:{part.number} の入力資料 {value} — {exc}")
                    continue
                for target in links or (plain,):
                    try:
                        url = urlsplit(target.replace("\\", "/"))
                        if url.netloc or url.scheme and len(url.scheme) != 1 or not url.path:
                            continue
                        relative = Path(unquote(url.path))
                        if relative.suffix.lower() not in TEXT:
                            continue
                        candidates = {(path.parent / relative).resolve()}
                        if not links and not target.startswith(("./", "../", ".\\", "..\\")):
                            candidates.add((root / relative).resolve())
                        if not all(candidate.is_relative_to(root) for candidate in candidates):
                            raise ValueError("参照先が案件外にある")
                        existing = {candidate for candidate in candidates if candidate.is_file()}
                        if not existing:
                            raise ValueError("参照先のファイルが存在しない")
                        if len(existing) > 1:
                            raise ValueError("参照先が複数ある。文書からの相対リンクを指定する")
                        queue.extend(existing - seen)
                    except (OSError, RuntimeError, ValueError) as exc:
                        problems.append(f"{path.name}:{part.number} の入力資料 {target} — {exc}")
    return versions, list(dict.fromkeys(problems))


def upstream_fields(heading: str, headers: list[str], raw: list[str], values: list[str]) -> tuple[str, ...]:
    if len(headers) == 2 and headers[0] in {"記録項目", "項目", "項目名"} and headers[1] in {"内容", "値", "記録"}:
        return tuple(raw[1:2]) if values and SOURCE_FIELD.search(values[0]) else ()
    return tuple(value for header, value in zip(headers, raw) if SOURCE_FIELD.search(header) or (
        SOURCE_SECTION.search(heading) and re.search(r"資料|原本|参照先|出典|情報源|パス", header)))


def logical_lines(content: str) -> Iterator[tuple[int, str]]:
    """Join Markdown soft wraps inside prose while preserving block/list and source-line boundaries."""
    number = 0
    buffer = ""
    for line_number, line in enumerate(content.splitlines(), 1):
        if buffer and line and not re.match(r"^\s*(?:[>#|~\[*+`-]|\d+\.\s)|^\s", line):
            buffer += line.strip()
        else:
            if buffer:
                yield number, buffer
            number, buffer = line_number, line
        if (not line or re.search(r"[。.!?！？:：]\s*$", line) or
                re.match(r"^\s*(?:[>#|~\[`]|\d+\.\s)|^\s", line)):
            yield number, buffer
            buffer = ""
    if buffer:
        yield number, buffer


def passages(content: str) -> Iterator[Passage]:
    content = re.sub(r"<!--.*?(?:-->|\Z)", lambda m: "\n" * m[0].count("\n"), content, flags=re.S)
    headings: dict[int, str] = {}
    fence = previous = ""
    headers = []
    for number, raw in logical_lines(content):
        stripped = raw.strip()
        marker = re.match(r"^(`{3,}|~{3,})", stripped)
        if fence:
            if marker and marker[1][0] == fence[0] and len(marker[1]) >= len(fence) and stripped == marker[1]:
                fence = ""
            continue
        if marker:
            fence, previous = marker[1], ""
            continue
        if not stripped or stripped.startswith(">") or raw.startswith(("    ", "\t")):
            previous, headers = "", []
            continue
        heading = re.match(r"^(#{1,6})\s+(.+)", stripped)
        if heading:
            level = len(heading[1])
            headings = {k: v for k, v in headings.items() if k < level}
            headings[level] = visible(heading[2])
            previous, headers = "", []
            continue
        if any(IGNORED_HEADING.search(h) for h in headings.values()):
            continue
        title = next(reversed(headings.values()), "")
        context = " ".join(TICKET_OR_SPEC.findall(" ".join(headings.values())))
        if stripped.startswith("|"):
            raw_values = cells(stripped)
            values = [visible(value) for value in raw_values]
            if not headers:
                headers = values
            elif values and not all(re.fullmatch(r":?-+:?", v) for v in values):
                normalized = [re.sub(r"（該当時）$", "", key) for key in headers]
                yield Passage(number, " ｜ ".join(values), context, dict(zip(normalized, values)), links_in(stripped),
                              upstream_fields(title, normalized, raw_values, values))
            previous = ""
            continue
        headers = []
        plain = re.sub(r"^(?:[-*+]|\d+[.)])\s+", "", stripped)
        line = visible(plain)
        if not line or IGNORED_LINE.match(line):
            previous = ""
            continue
        if line != visible(stripped):
            previous = ""
        for sentence in re.split(r"[。！？!?；;]", line):
            if not sentence.strip() or IGNORED_LINE.match(sentence):
                continue
            anchors = TICKET_OR_SPEC.findall(sentence)
            if any(not ISSUE_ID.fullmatch(key) for key in anchors):
                previous = " ".join(anchors)
            elif anchors:
                previous = " ".join([previous, *anchors])
            yield Passage(number, sentence, context + " " + previous, {}, links_in(stripped),
                          (plain,) if SOURCE_SECTION.search(title) else ())


def deadline(label: str, origin: str, receiving: str, order: Sequence[str], scope: Sequence[str]) -> str:
    if label in CURRENT:
        return origin or receiving
    if label in NEXT:
        if not origin:
            return receiving
        if origin in order:
            later = order[order.index(origin) + 1:]
            # At the end of the lifecycle an unresolved decision has no receiving phase.
            return next((step for step in later if step in scope), later[0] if later else origin)
        return receiving
    return next((key for key, label_ja in NAMES.items() if label in (key, label_ja)), "")


def clean_subject(text: str) -> str:
    text = TICKET_OR_SPEC.sub(" ", text)
    text = re.sub(r"^(?:課題|仕様|契約)\s*(?:ID)?\s*[:：]\s*", "", text.strip())
    return re.sub(r"(?:については?|に関しては?|[はをがの])$", "", text.strip()).strip(" 　:：、,。・()（）")


def declarations(section: Passage, origin: str, receiving: str, order: Sequence[str], scope: Sequence[str]):
    fields = section.fields
    if "判定工程" in fields and "確定対象" in fields:
        label = PHASE.search(fields["判定工程"])
        if any(fields.values()):
            yield (fields["確定対象"], deadline(label[0], origin, receiving, order, scope) if label else "",
                   "start" if ENTRY.search(fields["判定工程"]) else "finish", "")
        return
    field_subject = next((fields[k] for k in SUBJECT_HEADERS if fields.get(k)), "")
    for value in fields.values() if fields else [section.text]:
        for sentence in re.split(r"[。！？!?；;｜\n]", value):
            sentence = sentence.strip()
            if named := NAMED.search(sentence):
                yield clean_subject(named[2]), deadline(named["phase"], origin, receiving, order, scope), "finish", "decision"
                continue
            stage = AT_PHASE.search(sentence)
            if stage and (action := ACTION.search(sentence, stage.end())):
                if re.match(r"(?:場合|とき|際|ことができ|ならば|という(?:例|記録))", sentence[action.end():]):
                    continue
                subject = (clean_subject(sentence[stage.end():action.start()])
                           or clean_subject(sentence[:stage.start()]) or field_subject)
                due = deadline(stage["phase"], origin, receiving, order, scope)
                kind = "work" if VERIFICATION.match(action[0]) else "decision"
                if due or stage["phase"] not in NEXT:
                    yield subject, due, "start" if ENTRY.search(stage[0]) else "finish", kind
                continue
            pending = OPEN_END.search(sentence)
            prefix = OPEN_PREFIX.match(sentence)
            if pending or prefix:
                subject = clean_subject(sentence[:pending.start()] if pending else prefix[1])
                operational = pending and pending["state"] == "保留" and re.search(r"(?:場合|時|とき|なら)[、，,は]", subject)
                if subject and not PRODUCT.search(subject) and not operational:
                    yield subject, origin or receiving, "finish", "decision"
                continue
            if fields and re.fullmatch(OPEN + "|" + DEFER, sentence, re.I):
                status_header = next((key for key, cell in fields.items() if cell == sentence), "")
                if status_header in {"確定状況", "判断状況", "決定状況", "確認状況", "対応予定"}:
                    if field_subject:
                        yield field_subject, origin or receiving, "finish", "decision"


def compact(value: str) -> str:
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", value).casefold())


ENUMERATOR = r"(?:・|、|,|／|/|および|及び|ならびに|並びに|(?<=[一-龯ァ-ヶ々])と(?=[一-龯ァ-ヶ々]))"


def subjects(value: str) -> list[str]:
    terms = re.split(ENUMERATOR, value)
    return [compact(part) for part in terms if compact(part)]


def contains_path(text: str, name: str) -> bool:
    # A path suffix in another directory is not the registered source.
    return bool(re.search(r"(?<![\w./-])" + re.escape(name) + r"(?=$|[\s#：:、,。)）\]|])", text.replace("\\", "/")))


def origin_matches(item: Obligation, row: dict, named: bool) -> bool:
    evidence = " ".join(row.get(field, "") for field in ("確認事項", "影響する項目・範囲（補足）", "判断根拠・参照先", "反映先"))
    refs = set(TICKET_OR_SPEC.findall(evidence))
    if item.references:
        if refs.intersection(item.references) or any(contains_path(evidence, ref) for ref in item.references if "/" in ref or "." in ref):
            return True
        families = {ref.rsplit("-", 1)[0] for ref in item.references}
        if any(ref.rsplit("-", 1)[0] in families for ref in refs):
            return False
    return named or (not item.references and contains_path(evidence, item.source))


def submitted_reflection(root: Path, row: dict, documents: dict[str, list[Passage]]) -> bool:
    from decision_contents import targets
    try:
        versions = json.loads(row.get("確認版", ""))
        destinations = targets(row.get("反映先", ""))
    except (TypeError, ValueError):
        return False
    if not isinstance(versions, dict):
        return False
    reachable = set(versions).intersection(documents)
    for name, parts in documents.items():
        parent = (root / name).parent
        links = {(parent / unquote(urlsplit(link).path)).resolve() for part in parts for link in part.links
                 if not urlsplit(link).scheme and not urlsplit(link).netloc and urlsplit(link).path}
        for proof in versions:
            file = root / proof
            spellings = {proof}
            if file.is_relative_to(parent):
                spellings.add(file.relative_to(parent).as_posix())
            if file.resolve() in links or any(contains_path(part.text, path) for part in parts for path in spellings):
                reachable.add(proof)
    explicit = {target.path for target in destinations if target.path}
    if not explicit.issubset(reachable):
        return False
    if any(not target.path for target in destinations):
        # Unqualified legacy IDs may identify a document or a linked attachment.
        from decision_contents import markdown_fields
        for target in (target for target in destinations if not target.path):
            if not any(Path(name).suffix.lower() in TEXT and
                       markdown_fields((root / name).read_bytes(), target.anchor, row.get("確認事項", ""))
                       for name in reachable):
                return False
    return True


def same_field(term: str, label: str, question: str, fields: Iterable[str] = ()) -> bool:
    if term == label or (len(label) > 1 and term.endswith(label)):
        return True
    if not label.endswith(term):
        return False
    if label in question:
        return True
    # In「再試行の上限回数・間隔」the same modifier applies to both explicitly listed fields.
    qualifier = label.removesuffix(term).removesuffix("の")
    earlier = [re.escape(field.removeprefix(qualifier + "の")) for field in fields if field != term]
    if not qualifier or not earlier:
        return False
    member = "(?:" + "|".join(earlier) + ")"
    expression = (rf"(?:^|[のはがをにで、。:：()]){re.escape(qualifier)}の(?:{member}{ENUMERATOR})+"
                  rf"{re.escape(term)}(?=$|{ENUMERATOR}|[をはがのに？?：:。])")
    return bool(re.search(expression, question))


def answered_terms(row: dict, terms: set[str]) -> set[str]:
    """An enumerated decision needs a value for each named field. A label list is not a decision."""
    from decision_contents import QUANTITY, clauses, field_value, quantity_pair
    complete = set()
    question = compact(row.get("確認事項", ""))
    for clause in clauses(row.get("回答・決定内容", "").replace("・", "、")):
        quantity = QUANTITY.fullmatch(clause)
        key, value = quantity_pair(quantity) if quantity else field_value(clause)
        if (not key or not value or re.search(OPEN + "|" + DEFER, value, re.I)
                or value.endswith(("について", "に関して"))):
            continue
        label = compact(key).removesuffix("を").replace("最大", "上限").replace("最小", "下限")
        for term in terms:
            count = quantity and term == "回数" and label in {"上限回数", "下限回数"}
            if same_field(term, label, question, terms) or count:
                complete.add(term)
    return complete


def match(item: Obligation, work: str, rows: Mapping[str, dict], submitted: dict[str, list[Passage]]):
    terms = subjects(item.subject)
    links = set(item.tickets)
    for parts in submitted.values():
        for part in parts:
            context = part.context + " " + part.text
            if (not item.references or set(item.references).intersection(TICKET_OR_SPEC.findall(context))) and all(
                    term in compact(part.text) for term in terms):
                links.update(key for key in TICKET_OR_SPEC.findall(part.text) if ISSUE_ID.fullmatch(key))
    if item.bound:
        candidates = set(item.bound)
        if links - candidates:
            return candidates, ["登録済みの課題 " + "、".join(sorted(candidates)) + " と提出文書の課題 ID が一致しない"]
    elif links:
        candidates = links
    else:
        candidates = {key for key, row in rows.items() if row.get("作業 ID") == work and row.get("判定工程") == item.phase
                      and origin_matches(item, row, False) and all(t in compact(row.get("確認事項", "")) for t in terms)}
        if len(candidates) > 1:
            return set(), ["同じ対象の候補 " + "、".join(sorted(candidates)) + " がある。成果物の該当箇所に採用する課題 ID を記録する"]
    if not candidates:
        return set(), ["元仕様 ID（ID がない場合は元資料のパス）と確定対象を課題管理表に登録し、"
                       "決定責任者を特定する。顧客判断は本人に質問し、開発判断は根拠と反映先を記録する"]
    problems = []
    covered, answered = set(), set()
    for key in sorted(candidates):
        row = rows.get(key)
        if not row:
            problems.append(f"課題 {key} を課題管理表に登録し、決定責任者と判定工程を確認する")
            continue
        covered_here = {term for term in terms if term in compact(row.get("確認事項", ""))}
        if (not covered_here or row.get("判定工程") != item.phase or not origin_matches(item, row, bool(links))
                or key in item.bound and row.get("作業 ID") != work):
            problems.append(f"課題 {key} の確認事項・元仕様 ID・判定工程を原文と一致させる")
        covered.update(covered_here)
        if row.get("状態") == "完了" and len(terms) > 1:
            answered.update(answered_terms(row, covered_here))
        elif row.get("状態") == "完了" and len(terms) == 1:
            # A scalar answer can inherit the subject of its question; an explicit key names its own subject.
            labels = re.findall(r"(?:^|[、,;；。\n])\s*([^=:：、,;；。\n]+?)\s*(?:=(?!=)|[：:](?![/\d]))",
                                row.get("回答・決定内容", ""))
            if labels and not any(same_field(terms[0], compact(label), compact(row.get("確認事項", ""))) for label in labels):
                problems.append(f"課題 {key} の回答に別の項目名がある。「回答・決定内容」に「{item.subject}=決定値」を記録し、"
                                "同じ項目の成果物を反映先に指定する")
    if set(terms) - covered and any(key in rows for key in candidates):
        problems.append("課題 " + "、".join(sorted(candidates)) + " の確認事項に確定対象の全項目を対応付ける")
    if len(terms) > 1 and candidates and all(rows.get(key, {}).get("状態") == "完了" for key in candidates):
        if missing := set(terms) - answered:
            problems.append("課題 " + "、".join(sorted(candidates)) + " の「回答・決定内容」に各項目を「項目名=決定値」で記録し、"
                            "成果物の反映先と照合する。確認が必要な項目 " + "、".join(sorted(missing)))
    return candidates, problems


def review(root: Path, phase: str, mode: str, work_id: str, sources: Mapping[str, str], documents: Iterable[str],
           rows: Mapping[str, dict], *, scope: Sequence[str] = (), retained: Iterable[dict] = (),
           point: str = "finish", unresolved: list[str] | None = None,
           incidental_text: Iterable[str] = ()) -> tuple[set[str], list[str], list[dict]]:
    """Return due ticket IDs, blocking findings and JSON records to retain on a retry."""
    order = ORDERS[mode]
    incidental_text = set(incidental_text)
    docs = dict.fromkeys(documents)
    submitted: dict[str, list[Passage]] = {}
    found = {}
    for record in retained:
        item = Obligation.restore(record)
        found[item.identity] = item
    active = {}
    problems = []
    for name, known in {**sources, **dict.fromkeys(docs, phase)}.items():
        path = Path(name)
        if (path.suffix.lower() not in TEXT and path.name.upper() != "README") or path == LEDGER:
            continue
        try:
            content = decode_text((root / name).read_bytes())
        except (OSError, UnicodeError) as exc:
            if isinstance(exc, UnicodeError) and name in incidental_text:
                continue
            problems.append(f"{name} の工程判断を読み取れない。{exc}")
            continue
        if not content.strip():
            if name not in incidental_text:
                problems.append(f"{name} に照合可能な本文がない。元資料を確認する")
            continue
        if re.match(r"^\s*#\s+課題管理表\s*$", content, re.M):
            continue
        title = re.search(r"^#\s+(.+)", content, re.M)
        origin = known or next((key for key, label in NAMES.items() if title and title[1].startswith(label)), "")
        parts = list(passages(content))
        if name in docs:
            submitted[name] = parts
        for part in parts:
            anchors = set(TICKET_OR_SPEC.findall(part.context + " " + part.text))
            tickets = tuple(sorted(key for key in anchors if ISSUE_ID.fullmatch(key)))
            references = anchors.difference(tickets)
            origin_path = part.fields.get("元仕様 ID・参照先", "")
            if origin_path and Path(origin_path).suffix.lower() in TEXT:
                references.add(origin_path)
            refs = tuple(sorted(references))
            for subject, due, timing, unfinished in declarations(part, origin, phase, order, scope):
                if not subject or not due:
                    problems.append(f"{name}:{part.number} の確定対象と判定工程を特定する。{part.text}")
                    continue
                item = Obligation(name, part.number, subject, due, timing, refs, tickets)
                if previous := found.get(item.identity):
                    item = replace(item, tickets=tickets or previous.tickets, bound=previous.bound)
                found[item.identity] = item
                if name in docs and unfinished:
                    active[item.identity] = unfinished
    ids = set()
    for item in found.values():
        overdue = (item.phase not in scope and item.phase in order and phase in order
                   and order.index(item.phase) < order.index(phase))
        if (item.phase != phase and not overdue) or (point == "start" and item.point != "start"):
            continue
        candidates, missing = match(item, work_id, rows, submitted)
        if candidates and not missing and not item.tickets and all(rows[key].get("作業 ID") == work_id for key in candidates):
            found[item.identity] = replace(item, bound=tuple(sorted(candidates)))
        ids.update(candidates)
        for key in sorted(candidates & rows.keys()):
            row = rows[key]
            owner = row.get("決定責任者") or "未登録"
            if row.get("状態") != "完了":
                next_step = "記録した決定を成果物に反映する" if row.get("状態") == "対応待ち" else (
                    "本人に質問して回答を記録する" if row.get("判断区分") == "顧客判断" else "根拠を確認して決定と反映を記録する")
                missing.append(f"課題 {key}（{row.get('状態') or '状態未記入'}、決定責任者 {owner}）。{next_step}")
            elif point == "finish":
                try:
                    reflected = submitted_reflection(root, row, submitted)
                except (OSError, ValueError, RuntimeError):
                    reflected = False
                if not reflected:
                    missing.append(f"課題 {key} の反映先を当該工程の成果物と照合する。決定責任者 {owner}")
        if item.identity in active:
            missing.append("提出文書の確定対象が未確定。判断結果と反映箇所を記載する")
        for identity, kind in active.items():
            other = found[identity]
            if (kind == "decision" and other.phase in order and item.phase in order
                    and order.index(other.phase) > order.index(item.phase)
                    and set(subjects(item.subject)).intersection(subjects(other.subject))
                    and (not item.references or not other.references or set(item.references).intersection(other.references))):
                missing.append(f"{other.source}:{other.line} が同じ判断を{NAMES[other.phase]}へ延期している。提出文書に確定した内容を反映する")
        references = " ".join(item.references)
        timing = "着手前" if item.point == "start" else "完了前"
        prefix = f"{item.source}:{item.line} {references}「{item.subject}」（{NAMES[item.phase]}の{timing}）"
        if unresolved is not None and missing and item.subject not in unresolved:
            unresolved.append(item.subject)
        problems.extend(f"{prefix} — {problem}" for problem in missing)
    records = [{**asdict(item), "references": list(item.references), "tickets": list(item.tickets),
                "bound": list(item.bound)} for _, item in sorted(found.items())]
    return ids, list(dict.fromkeys(problems)), records
