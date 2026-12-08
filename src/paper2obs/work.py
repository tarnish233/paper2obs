"""Immutable source, block anchors, and independent reading/translation budgets."""

from bisect import bisect_right
from dataclasses import asdict, dataclass
from functools import cached_property
from hashlib import sha256
import json
from pathlib import Path
import re
from tempfile import TemporaryDirectory
import unicodedata

from . import PaperError
from .extract import arxiv_id, extract_input, slug_for, versioned_arxiv_id
from .markdown import MD
from .visuals import PDF_REFERENCES_END, VISUAL_MODE

READ_CHARS = 90_000
TARGET_CHARS = 6_000
PROTECTION_VERSION = 2
LIST_PREFIX = re.compile(r"^( *)(?:[-+*]|\d+[.)]) +")
HEADING_NUMBER = re.compile(r"^\s*\d+(?:\.\d+)*\.?\s+")
CAPTION = re.compile(r"^(?:figure|fig\.?|table|algorithm)\s+[A-Z]?\d", re.I)
REFERENCES = re.compile(r"(?:references|bibliography|literature cited|参考文献)\s*[:：]?", re.I)
ACKNOWLEDGEMENTS = re.compile(r"(?:acknowledg(?:e)?ments?|致谢)\s*[:：]?", re.I)
APPENDIX = re.compile(r"(?:appendix|appendices)\b|附录", re.I)


@dataclass(frozen=True)
class Block:
    id: str
    kind: str
    start: int
    end: int
    text: str
    level: int = 0
    indent: str = ""
    page: int | None = None


@dataclass(frozen=True)
class SourceDocument:
    markdown: str

    @cached_property
    def lines(self) -> tuple[str, ...]:
        split = self.markdown.split("\n")
        return tuple(line + "\n" for line in split[:-1]) + ((split[-1],) if split[-1] else ())

    @cached_property
    def offsets(self) -> tuple[int, ...]:
        positions = [0]
        for line in self.lines:
            positions.append(positions[-1] + len(line))
        return tuple(positions)

    @cached_property
    def tokens(self):
        return MD.parse(self.markdown)

    @cached_property
    def backmatter(self) -> tuple[tuple[int, int, str], ...]:
        return _backmatter_ranges(self)


@dataclass
class Work:
    path: Path
    meta: dict
    document: SourceDocument
    blocks: list[Block]

    @property
    def markdown(self) -> str:
        return self.document.markdown

    @property
    def lines(self) -> tuple[str, ...]:
        return self.document.lines

    @property
    def protection_version(self) -> int:
        return self.meta.get("protection_version", 1)

    @cached_property
    def chapter_starts(self) -> tuple[int, ...]:
        headings = [b for b in self.blocks if b.kind == "heading"]
        if headings and headings[0].level == 1 and not HEADING_NUMBER.match(headings[0].text):
            headings = headings[1:]  # the document title is not a chapter boundary
        if not headings:
            return (0,)
        level = min(h.level for h in headings)
        return tuple(sorted({0, *(h.start for h in headings if h.level == level)}))


def _plain(inline) -> str:
    return " ".join((child.content for child in inline.children or [] if child.type in {"text", "code_inline"}))


def parse_blocks(document: SourceDocument, pages=()) -> list[Block]:
    tokens = document.tokens
    lines = document.lines
    blocks: list[Block] = []
    list_indents: list[str] = []
    quote_depth = 0
    references = iter((start, end) for start, end, kind in document.backmatter if kind == "references")
    refs = next(references, None)
    for i, token in enumerate(tokens):
        if token.type == "blockquote_open":
            quote_depth += 1
        if token.type == "blockquote_close":
            quote_depth -= 1
        if token.type == "list_item_open":
            row = lines[token.map[0]].expandtabs(4)
            marker = LIST_PREFIX.match(row)
            list_indents.append(" " * marker.end() if marker else (list_indents[-1] if list_indents else "  "))
        if token.type == "list_item_close":
            list_indents.pop()
        if token.type not in {"heading_open", "paragraph_open"} or not token.map or quote_depth:
            continue
        start, end = token.map
        while refs and start >= refs[1]:
            refs = next(references, None)
        if refs and refs[0] < start < refs[1]:
            continue  # keep the reference heading as a target, not the entries
        inline = tokens[i + 1]
        if inline.type != "inline":
            continue
        plain = _plain(inline).strip()
        level = int(token.tag[-1]) if token.type == "heading_open" else 0
        if level:
            if list_indents:  # preserve unusual headings nested inside list items as source
                continue
            kind = "heading"
        elif list_indents:
            kind = "list_item"
        else:
            kind = "caption" if CAPTION.match(plain) else "paragraph"
        if not re.search(r"[a-zA-Z]{2,}", plain):
            continue
        page = next((num for first, last, num in pages if first <= start < last), None)
        blocks.append(Block(f"b{len(blocks) + 1:05d}", kind, start, end, inline.content.strip(),
                            level, list_indents[-1] if list_indents else "", page))
    return blocks


def _backmatter_ranges(document: SourceDocument) -> tuple[tuple[int, int, str], ...]:
    """Find ranges of clearly headed references and acknowledgements in the original."""
    tokens = document.tokens
    headings = [(token.map[0], int(token.tag[-1]), HEADING_NUMBER.sub("", _plain(tokens[i + 1]).strip()))
                for i, token in enumerate(tokens) if token.type == "heading_open" and token.level == 0 and token.map]
    breaks = [t.map[0] for t in tokens if t.type == "html_block" and t.map
              and t.content.strip() == PDF_REFERENCES_END]
    ranges = []
    end = 0
    for i, (start, level, name) in enumerate(headings):
        if start < end:
            continue
        if REFERENCES.fullmatch(name):
            kind = "references"
        elif ACKNOWLEDGEMENTS.fullmatch(name):
            kind = "acknowledgements"
        else:
            continue
        # Keep a separately labelled appendix even when its source level is inconsistent.
        end = next((line for line, depth, label in headings[i + 1:] if depth <= level or APPENDIX.match(label)),
                   len(document.lines))
        if kind == "references":
            end = next((b for b in breaks if start < b < end), end)
        ranges.append((start, end, kind))
    return tuple(ranges)


def clean_title(value: str | None) -> str | None:
    if not isinstance(value, str) or not (title := " ".join(value.split())):
        return None
    try:
        is_id = arxiv_id(unicodedata.normalize("NFKC", title)) is not None
    except ValueError:
        is_id = False  # A title can contain punctuation that is invalid in a URL.
    return None if is_id else title


_FILENAME_TITLE = re.compile(r"\.(?:pdf|docx?|tex|dvi|ps|eps|rtf|odt|pptx?|xlsx?|zip|txt|md|html?|xml)$", re.I)
_PLACEHOLDER_TITLE = re.compile(r"(?:untitled|document|manuscript|draft|final|preprint|template|slides?|presentation|"
                                r"output|print|paper|latex|tex|word|ms\s?word)(?:\s*\d*)?", re.I)


def clean_metadata_title(value: str | None) -> str | None:
    """Document metadata is often a file name or an editor placeholder instead of the paper title."""
    title = clean_title(value)
    if title is None:
        return None
    if _FILENAME_TITLE.search(title) or "://" in title or _PLACEHOLDER_TITLE.fullmatch(title):
        return None
    return title


def _title_info(document: SourceDocument, blocks: list[Block], metadata_title: str | None = None,
                pages=()) -> tuple[str | None, str | None]:
    tokens = document.tokens
    first_page_end = next((end for _, end, page in pages if page == 1), 0) if pages else len(document.lines)
    for i, token in enumerate(tokens):
        if (token.type == "heading_open" and token.tag == "h1" and token.level == 0
                and token.map and token.map[0] < first_page_end):
            if title := clean_title(_plain(tokens[i + 1])):
                title_block = next((b.id for b in blocks if b.level == 1 and b.start == token.map[0]), None)
                return title, title_block
            break
    return clean_metadata_title(metadata_title), None


def _digest(text: str) -> str:
    return sha256(text.encode("utf-8")).hexdigest()


def prepare(source: tuple[str, str], path: Path) -> Work:
    path = path.expanduser().resolve()
    if path.exists():
        raise PaperError(f"工作目录已经存在：{path}。续跑请直接使用已有工作目录。")
    path.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=".paper2obs-", dir=path.parent) as tmp:
        staging = Path(tmp)
        extracted = extract_input(source, staging)
        markdown = extracted.markdown.strip() + "\n"
        document = SourceDocument(markdown)
        blocks = parse_blocks(document, extracted.page_ranges)
        if not blocks:
            raise PaperError("未识别出可翻译的英文块，请检查 PDF 的文本层或原文语言。")
        title, title_block = _title_info(document, blocks, extracted.title, extracted.page_ranges)
        warnings = list(extracted.warnings)
        if title is None and extracted.title and clean_metadata_title(extracted.title) is None:
            warnings.append("来源元数据题名看起来不是论文题名，已忽略；请用 --name 指定完整笔记名称。")
        source_info = {"kind": source[0], "locator": source[1], "extraction": extracted.kind}
        if extracted.input_sha256:
            source_info["sha256"] = extracted.input_sha256
        if source[0] == "arxiv":
            if resolved := extracted.resolved_locator or versioned_arxiv_id(source[1]):
                source_info["resolved_locator"] = resolved
            else:
                warnings.append("无法确认 arXiv 的确切版本；需要按版本查重时请使用带 vN 的链接。")
        meta = {
            "schema": 1,
            "protection_version": PROTECTION_VERSION,
            "source": source_info,
            "slug": slug_for(source),
            "title": title,
            "title_block": title_block,
            "source_sha256": _digest(markdown),
            "visuals": VISUAL_MODE,
            "page_ranges": extracted.page_ranges,
            "warnings": warnings,
            "blocks": [asdict(b) for b in blocks],
        }
        (staging / "source.md").write_text(markdown, encoding="utf-8")
        (staging / "manifest.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        if path.exists():
            raise PaperError(f"工作目录已经存在：{path}")
        staging.rename(path)
    return Work(path, meta, document, blocks)


def load(path: Path) -> Work:
    path = path.expanduser().resolve()
    try:
        meta = json.loads((path / "manifest.json").read_text(encoding="utf-8"))
        markdown = (path / "source.md").read_text(encoding="utf-8")
        if meta["schema"] != 1 or meta["source_sha256"] != _digest(markdown):
            raise PaperError("工作目录的原文或格式已变更，不能安全回填；请重新 prepare。")
        protection = meta.get("protection_version", 1)
        if type(protection) is not int or protection not in (1, PROTECTION_VERSION):
            raise PaperError("工作目录使用了不支持的占位符版本；请用兼容版本的 paper2obs 续跑。")
        document = SourceDocument(markdown)
        blocks = [Block(**b) for b in meta["blocks"]]
        if "title_block" not in meta:
            # Old manifests may have substituted the source filename or ID for a missing title.
            meta["title"], meta["title_block"] = _title_info(document, blocks, pages=meta.get("page_ranges", ()))
        return Work(path, meta, document, blocks)
    except (OSError, TypeError, KeyError, ValueError) as exc:
        raise PaperError(f"无法读取工作目录 {path}：{exc}") from exc


def plan_batches(work: Work, done: set[str], target_chars: int, read_chars: int) -> list[list[Block]]:
    if min(target_chars, read_chars) < 1:
        raise PaperError("读取预算和翻译预算必须大于零。")
    chapters = work.chapter_starts
    offsets = work.document.offsets
    groups: list[list[Block]] = []
    chapter = -1
    count = 0
    for block in work.blocks:
        if block.id in done:
            continue
        current = bisect_right(chapters, block.start)
        if offsets[block.end] - offsets[block.start] > read_chars:
            raise PaperError(f"{block.id} 单个块超过读取预算；请提高 --read-chars，不会把段落硬切开。")
        if (not groups or current != chapter or count + len(block.text) > target_chars
                or offsets[block.end] - offsets[groups[-1][0].start] > read_chars):
            groups.append([])
            count = 0
        groups[-1].append(block)
        chapter, count = current, count + len(block.text)
    return groups


def select_blocks(work: Work, ids: list[str]) -> list[Block]:
    selected = set(ids)
    if len(selected) != len(ids) or not selected:
        raise PaperError("必须提供一组非空、不重复的块 ID。")
    blocks = [b for b in work.blocks if b.id in selected]
    if len(blocks) != len(ids):
        missing = sorted(selected - {b.id for b in blocks})
        raise PaperError(f"不认识的块 ID：{', '.join(missing)}")
    return blocks


def reading_context(work: Work, targets: list[Block], budget: int, *, include_markdown: bool = True) -> dict:
    if not targets or budget < 1:
        raise PaperError("无法为空翻译目标或非正预算构建上下文。")
    offsets = work.document.offsets

    def context(scope, start, end):
        data = {"scope": scope, "from_line": start + 1, "to_line": end}
        if include_markdown:
            data["markdown"] = work.markdown[offsets[start]:offsets[end]]
        return data

    if len(work.markdown) <= budget:
        return context("document", 0, len(work.lines))

    starts = (*work.chapter_starts, len(work.lines))
    first, last = targets[0].start, targets[-1].end
    lo, hi = starts[bisect_right(starts, first) - 1], starts[bisect_right(starts, last - 1)]
    if offsets[last] - offsets[first] > budget:
        raise PaperError("目标之间的连续正文超过读取预算；请缩小翻译目标或提高 --read-chars。")
    scope = "chapter"
    start, end = lo, hi
    if offsets[end] - offsets[start] > budget:
        # For a single unusually long chapter, take a contiguous window of whole blocks.
        scope = "section-window"
        cuts = sorted({lo, hi, *(p for b in work.blocks for p in (b.start, b.end) if lo <= p <= hi)})
        left, right = cuts.index(first), cuts.index(last)
        while True:
            prepend = left > 0 and offsets[cuts[right]] - offsets[cuts[left - 1]] <= budget
            append = right + 1 < len(cuts) and offsets[cuts[right + 1]] - offsets[cuts[left]] <= budget
            if prepend and (not append or offsets[first] - offsets[cuts[left]] <= offsets[cuts[right]] - offsets[last]):
                left -= 1
            elif append:
                right += 1
            else:
                break
        start, end = cuts[left], cuts[right]
    else:
        before = next((b for b in reversed(work.blocks) if b.end <= start), None)
        after = next((b for b in work.blocks if b.start >= end), None)
        if before and offsets[end] - offsets[before.start] <= budget:
            start = before.start
        if after and offsets[after.end] - offsets[start] <= budget:
            end = after.end
    return context(scope, start, end)


def global_context(work: Work, scope: str) -> dict:
    note = work.path / "context.md"
    glossary = work.path / "glossary.md"
    result = {"title": work.meta["title"]} if work.meta["title"] else {}
    if glossary.is_file():
        result["glossary"] = glossary.read_text(encoding="utf-8")
    if note.is_file():
        result["paper_notes"] = note.read_text(encoding="utf-8")
    if scope != "document":
        headings = [b for b in work.blocks if b.kind == "heading"]
        result["outline"] = [b.text.replace("\n", " ") for b in headings][:60]
        abstract = next((b for b in headings if b.text.strip("* ").lower() == "abstract"), None)
        if abstract:
            body = []
            for b in work.blocks:
                if b.start < abstract.end:
                    continue
                if b.kind == "heading" or sum(map(len, body)) + len(b.text) > 5000:
                    break
                body.append(b.text)
            if body:
                result["abstract"] = "\n\n".join(body)
    return result
