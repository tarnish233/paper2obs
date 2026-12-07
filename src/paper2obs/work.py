"""Immutable source, block anchors, and independent reading/translation budgets."""

from bisect import bisect_right
from dataclasses import asdict, dataclass
from hashlib import sha256
import json
from pathlib import Path
import re
from tempfile import TemporaryDirectory

from markdown_it import MarkdownIt
from mdit_py_plugins.dollarmath import dollarmath_plugin

from . import PaperError
from .extract import extract_input, slug_for

READ_CHARS = 90_000
TARGET_CHARS = 6_000
MD = MarkdownIt("commonmark").enable("table").use(dollarmath_plugin)
LIST_PREFIX = re.compile(r"^( *)(?:[-+*]|\d+[.)]) +")
HEADING_NUMBER = re.compile(r"^\s*\d+(?:\.\d+)*\.?\s+")
CAPTION = re.compile(r"^(?:figure|fig\.?|table|algorithm)\s+[A-Z]?\d", re.I)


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


@dataclass
class Work:
    path: Path
    meta: dict
    markdown: str
    blocks: list[Block]

    @property
    def lines(self) -> list[str]:
        split = self.markdown.split("\n")
        return [line + "\n" for line in split[:-1]] + ([split[-1]] if split[-1] else [])

    def offsets(self) -> list[int]:
        positions = [0]
        for line in self.lines:
            positions.append(positions[-1] + len(line))
        return positions

    def chapter_starts(self) -> list[int]:
        headings = [b for b in self.blocks if b.kind == "heading"]
        if headings and headings[0].level == 1 and not HEADING_NUMBER.match(headings[0].text):
            headings = headings[1:]  # the document title is not a chapter boundary
        if not headings:
            return [0]
        level = min(h.level for h in headings)
        return sorted({0, *(h.start for h in headings if h.level == level)})


def _plain(inline) -> str:
    return " ".join((child.content for child in inline.children or [] if child.type in {"text", "code_inline"}))


def parse_blocks(markdown: str, pages=()) -> list[Block]:
    tokens = MD.parse(markdown)
    lines = markdown.split("\n")
    blocks: list[Block] = []
    list_indents: list[str] = []
    quote_depth = 0
    refs_level = 0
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
        inline = tokens[i + 1]
        if inline.type != "inline":
            continue
        plain = _plain(inline).strip()
        level = int(token.tag[-1]) if token.type == "heading_open" else 0
        if level:
            if list_indents:  # preserve unusual headings nested inside list items as source
                continue
            if refs_level and level <= refs_level:
                refs_level = 0
            is_refs = re.fullmatch(r"(?:references|bibliography|literature cited|参考文献)\s*:?", HEADING_NUMBER.sub("", plain), re.I)
            if is_refs:
                refs_level = level
            elif refs_level:
                continue
            kind = "heading"
        elif refs_level:
            continue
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


def _title(markdown: str, fallback: str) -> str:
    tokens = MD.parse(markdown)
    for i, token in enumerate(tokens):
        if token.type == "heading_open" and token.tag == "h1" and tokens[i + 1].type == "inline":
            return _plain(tokens[i + 1]).strip() or fallback
    return fallback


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
        blocks = parse_blocks(markdown, extracted.page_ranges)
        if not blocks:
            raise PaperError("未识别出可翻译的英文块，请检查 PDF 的文本层或原文语言。")
        slug = slug_for(source)
        meta = {
            "schema": 1,
            "source": {"kind": source[0], "locator": source[1], "extraction": extracted.kind},
            "slug": slug,
            "title": _title(markdown, Path(source[1]).stem if source[0] == "pdf" else source[1]),
            "source_sha256": _digest(markdown),
            "page_ranges": extracted.page_ranges,
            "warnings": extracted.warnings,
            "blocks": [asdict(b) for b in blocks],
        }
        (staging / "source.md").write_text(markdown, encoding="utf-8")
        (staging / "manifest.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        if path.exists():
            raise PaperError(f"工作目录已经存在：{path}")
        staging.rename(path)
    return Work(path, meta, markdown, blocks)


def load(path: Path) -> Work:
    path = path.expanduser().resolve()
    try:
        meta = json.loads((path / "manifest.json").read_text(encoding="utf-8"))
        markdown = (path / "source.md").read_text(encoding="utf-8")
        if meta["schema"] != 1 or meta["source_sha256"] != _digest(markdown):
            raise PaperError("工作目录的原文或格式已变更，不能安全回填；请重新 prepare。")
        return Work(path, meta, markdown, [Block(**b) for b in meta["blocks"]])
    except (OSError, TypeError, KeyError, ValueError) as exc:
        raise PaperError(f"无法读取工作目录 {path}：{exc}") from exc


def plan_batches(work: Work, done: set[str], target_chars: int, read_chars: int) -> list[list[Block]]:
    if min(target_chars, read_chars) < 1:
        raise PaperError("读取预算和翻译预算必须大于零。")
    chapters = work.chapter_starts()
    offsets = work.offsets()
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


def reading_context(work: Work, targets: list[Block], budget: int) -> dict:
    if not targets or budget < 1:
        raise PaperError("无法为空翻译目标或非正预算构建上下文。")
    offsets = work.offsets()
    if len(work.markdown) <= budget:
        return {"scope": "document", "from_line": 1, "to_line": len(offsets) - 1, "markdown": work.markdown}

    starts = work.chapter_starts() + [len(offsets) - 1]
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
    return {"scope": scope, "from_line": start + 1, "to_line": end, "markdown": work.markdown[offsets[start]:offsets[end]]}


def global_context(work: Work, scope: str) -> dict:
    note = work.path / "context.md"
    glossary = work.path / "glossary.md"
    result = {"title": work.meta["title"]}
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
