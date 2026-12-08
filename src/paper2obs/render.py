"""Render Markdown deterministically; emit no final note until all targets pass checks."""

from dataclasses import dataclass
import errno
import json
import os
from pathlib import Path
import re
import shutil
from tempfile import NamedTemporaryFile
import unicodedata
from urllib.parse import quote

from . import PaperError
from .extract import versioned_arxiv_id
from .markdown import MD, asset_images, rewrite_asset_images
from .protocol import restore, status
from .visuals import PDF_REFERENCES_END, TABLE_CONTEXT, VISUAL_MODE
from .work import Block, HEADING_NUMBER, LIST_PREFIX, SourceDocument, Work, clean_title


_NAME_CHARACTERS = str.maketrans('/\\:<>"|?*#^[]', '／＼：＜＞＂｜？＊＃＾［］')
_RESERVED_STEM = re.compile(r"(?:CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])", re.I)
# Keep non-ASCII names readable; encode only what breaks a Markdown destination or round-tripping.
_LINK_UNSAFE = re.compile(r"[ ()<>#?%\"\\]")


def _title_translation(work: Work, values: dict[str, str], *, markdown: bool = False) -> str | None:
    title_id = work.meta["title_block"]
    if title_id in values:
        block = next(b for b in work.blocks if b.id == title_id)
        return restore(block, values[title_id], protection_version=work.protection_version, escape_markdown=markdown)
    return None


def _note_stem(text: str, *, option: str | None = None) -> str:
    if option and re.search(r"[/\\\x00-\x1f\x7f]", text):
        raise PaperError(f"{option} 只接受名称，不接受路径或控制字符；输出目录请用 --out。")
    value = unicodedata.normalize("NFC", " ".join(text.split()))
    if option == "--name" and value.lower().endswith(".md"):
        value = value[:-3]
    value = "".join(c for c in value if unicodedata.category(c) != "Cc").translate(_NAME_CHARACTERS).strip(" .")
    value = value.encode("utf-8")[:220].decode("utf-8", errors="ignore").rstrip(" .")
    if not value:
        raise PaperError(f"{option or '--name'} 没有可用的名称。")
    if _RESERVED_STEM.fullmatch(value.partition(".")[0]):
        value = "_" + value
    return value


def _default_note_title(work: Work, values: dict[str, str]) -> str:
    if translated := _title_translation(work, values, markdown=True):
        inline = MD.parseInline(translated)[0]
        text = "".join(t.content for t in inline.children or [] if t.type in {"text", "code_inline", "math_inline"})
        if title := clean_title(text):
            return title
    if title := work.meta["title"]:
        return title
    raise PaperError("未识别到可用的论文题名，请用 --name 指定完整笔记名称。")


def _column_heading(block: Block, zh: str) -> str:
    english = " ".join(block.text.splitlines())
    if number := HEADING_NUMBER.match(block.text):
        zh = f"{number[0].strip()} {zh}"
    return (f'{"#" * block.level} <span class="paper2obs-heading"><span lang="en">{english}</span> '
            f'<span lang="zh-CN">{zh}</span></span>\n')


def _column_pair(block: Block, source_line: str, zh: str) -> str:
    # Put the pair inside the existing list item, not inside two separate lists.
    indent = block.indent
    marker = LIST_PREFIX.match(source_line.expandtabs(4)) if indent else None
    start = marker[0] if marker else indent
    kind = "paper2obs-pair-caption" if block.kind == "caption" else "paper2obs-pair"
    english = "".join(f"{indent}> > {line}\n" for line in block.text.split("\n"))
    return (
        f"{start}> [!{kind}] 中英对照\n{indent}>\n"
        f"{indent}> > [!paper2obs-en] English\n{english}{indent}>\n"
        f"{indent}> > [!paper2obs-zh] 中文\n{indent}> > {zh}\n"
    )


def _hidden_lines(work: Work, include_backmatter: bool) -> set[int]:
    ranges = [] if include_backmatter else [(start, end) for start, end, _ in work.document.backmatter]
    ranges.extend(t.map for t in work.document.tokens if t.type == "html_block" and t.map
                  and (t.content.startswith(TABLE_CONTEXT) or t.content.strip() == PDF_REFERENCES_END))
    return {line for start, end in ranges for line in range(start, end)}


def render_markdown(work: Work, values: dict[str, str], *, include_backmatter: bool = False,
                    attachments: Path | None = None) -> str:
    source = work.meta["source"]
    title = work.meta["title"]
    title_zh = clean_title(_title_translation(work, values))
    locator = source["locator"]
    props = {"title": title} if title else {}
    if source["kind"] == "arxiv":
        resolved = source.get("resolved_locator") or versioned_arxiv_id(locator)
        props["source"] = f"https://arxiv.org/abs/{resolved or locator}"
        if resolved:
            props["source_id"] = f"arxiv:{resolved.casefold()}"
    else:
        props["source"] = Path(locator).name
        if digest := source.get("sha256"):
            props["source_id"] = f"pdf:sha256:{digest}"
    props.update(extraction=source["extraction"], note_type="paper-translation")
    if aliases := list(dict.fromkeys(alias for alias in (title, title_zh) if alias)):
        props["aliases"] = aliases
    if title_zh:
        props["title_zh"] = title_zh
    props["cssclasses"] = ["paper2obs-columns"]
    frontmatter = ["---\n", *(f"{k}: {json.dumps(v, ensure_ascii=False)}\n" for k, v in props.items()), "tags: [paper]\n---\n\n"]
    parts = []
    lines = list(work.lines)
    for i in _hidden_lines(work, include_backmatter):
        lines[i] = ""  # Keep original line indexes for reinsertion.
    cursor = 0
    for block in work.blocks:
        if not lines[block.start]:
            continue
        parts.extend(lines[cursor:block.start])
        zh = restore(block, values[block.id], protection_version=work.protection_version)
        if block.kind == "heading":
            parts.append(_column_heading(block, zh))
        else:
            parts.append(_column_pair(block, lines[block.start], zh))
            if block.end < len(lines) and lines[block.end].strip():
                parts.append("\n")
        cursor = block.end
    parts.extend(lines[cursor:])
    body = "".join(parts)
    if attachments is not None:
        folder = _LINK_UNSAFE.sub(lambda match: quote(match[0], safe=""), attachments.name)
        document = SourceDocument(body)
        lines = list(document.lines)
        rewrite_asset_images(document.tokens, lines, folder)
        body = "".join(lines)
    return "".join(frontmatter) + body


def _attachment_sources(work: Work, include_backmatter: bool) -> tuple[Path, ...]:
    tokens = work.document.tokens
    images = list(asset_images(tokens))
    legacy = work.meta.get("visuals") != VISUAL_MODE and (images or "复杂表格见原文" in work.markdown)
    hidden = _hidden_lines(work, include_backmatter)
    table = any((t.type == "table_open" or (t.type == "html_block" and re.search(r"<table\b", t.content, re.I)))
                and (not t.map or t.map[0] not in hidden) for t in tokens)
    if legacy or table:
        raise PaperError("工作区仍含旧版图表或未转换的表格，请从原文重新 prepare 到新工作区；旧译文不受影响。")
    names = sorted({name for token, _, _, name in images if token.map[0] not in hidden})
    return tuple(work.path / "assets" / name for name in names)


@dataclass(frozen=True)
class OutputPlan:
    note: Path
    attachments: Path | None
    files: tuple[Path, ...]
    predicted_conflicts: tuple[Path, ...]


def _output_plan(work: Work, out_dir: Path, *, name: str | None, method: str | None,
                 values: dict[str, str], include_backmatter: bool) -> OutputPlan:
    files = _attachment_sources(work, include_backmatter)
    out_dir = out_dir.expanduser().resolve()
    for parent in (out_dir, *out_dir.parents):
        if parent.exists() and not parent.is_dir():
            raise PaperError(f"输出目录不可用：{parent} 不是目录。")
    method_stem = _note_stem(method, option="--method") if method is not None else None
    title_id = work.meta["title_block"]
    final = name is not None or title_id is None or title_id in values
    if name is not None:
        stem = _note_stem(name, option="--name")
    else:
        title = _default_note_title(work, values)
        stem = _note_stem(f"{method_stem}：{title}" if method_stem else title)
    note = out_dir / f"{stem}.md"
    attachments = out_dir / f"{method_stem or stem}.assets" if files else None
    predicted = []
    for target, known in ((note, final), (attachments, final or method_stem is not None)):
        if target is not None and (target.exists() or target.is_symlink()):
            if known:
                raise PaperError(f"输出已存在，不会覆盖笔记或附件：{target}")
            predicted.append(target)
    for file in files:
        if not file.is_file() or file.is_symlink():
            raise PaperError(f"原文引用的附件不存在或不可用：{file}")
    return OutputPlan(note, attachments, files, tuple(predicted))


def preflight(work: Work, out_dir: Path, *, name: str | None = None, method: str | None = None,
              values: dict[str, str] | None = None, include_backmatter: bool = False) -> list[Path]:
    """Reject known conflicts; only warn when a title translation could still change the paths."""
    return list(_output_plan(work, out_dir, name=name, method=method, values=values or {},
                             include_backmatter=include_backmatter).predicted_conflicts)


def _publish(temp: Path, note: Path, markdown: str) -> None:
    """Publish without a race that could overwrite an existing note."""
    try:
        os.link(temp, note)
    except FileExistsError:
        raise
    except OSError as exc:
        if exc.errno not in {errno.ENOTSUP, errno.EOPNOTSUPP, errno.ENOSYS, errno.EPERM}:
            raise
        # Exclusive create preserves non-overwrite; on error remove only the file we created.
        created = committed = False
        try:
            with open(note, "x", encoding="utf-8") as f:
                created = True
                f.write(markdown)
            note.chmod(0o644)
            committed = True
        finally:
            if created and not committed:
                note.unlink(missing_ok=True)


def render(work: Work, out_dir: Path, *, name: str | None = None, method: str | None = None,
           include_backmatter: bool = False) -> tuple[Path, Path | None]:
    report = status(work)
    if not report.ok:
        missing = ", ".join(report.missing[:10])
        detail = "；".join(report.errors[:4])
        raise PaperError(f"质检未通过，不写入 Vault。缺译 {len(report.missing)} 块（{missing}）。{detail}")
    plan = _output_plan(work, out_dir, name=name, method=method, values=report.values,
                        include_backmatter=include_backmatter)
    note, attachments = plan.note, plan.attachments
    markdown = render_markdown(work, report.values, include_backmatter=include_backmatter, attachments=attachments)
    note.parent.mkdir(parents=True, exist_ok=True)
    created_assets = published = False
    temp = None
    try:
        with NamedTemporaryFile("w", encoding="utf-8", dir=note.parent, delete=False) as f:
            temp = Path(f.name)
            f.write(markdown)
        os.chmod(temp, 0o644)
        if attachments is not None:
            try:
                attachments.mkdir()
            except FileExistsError as exc:
                raise PaperError(f"输出已存在，不会覆盖附件：{attachments}") from exc
            created_assets = True
            for file in plan.files:
                shutil.copy2(file, attachments / file.name)
        _publish(temp, note, markdown)
        published = True
    except FileExistsError as exc:
        raise PaperError(f"输出已存在，不会覆盖笔记：{note}") from exc
    except OSError as exc:
        raise PaperError(f"无法发布笔记：{exc}") from exc
    finally:
        try:
            if attachments is not None and created_assets and not published:
                shutil.rmtree(attachments)
        finally:
            if temp is not None:
                temp.unlink(missing_ok=True)
    return note, attachments
