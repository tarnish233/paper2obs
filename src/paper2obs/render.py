"""Render Markdown deterministically; emit no final note until all targets pass checks."""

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
from .protocol import restore, status
from .visuals import PDF_REFERENCES_END, TABLE_CONTEXT, VISUAL_MODE
from .work import Block, HEADING_NUMBER, LIST_PREFIX, MD, Work, backmatter_ranges, clean_title


ASSET_LINK = re.compile(r"(\]\()\./assets/([^/()\s]+)(?=\s|\))")
_NAME_CHARACTERS = str.maketrans('/\\:<>"|?*#^[]', '／＼：＜＞＂｜？＊＃＾［］')
_RESERVED_STEM = re.compile(r"(?:CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])", re.I)
# Keep non-ASCII names readable; encode only what breaks a Markdown destination or round-tripping.
_LINK_UNSAFE = re.compile(r"[ ()<>#?%\"\\]")


def _title_translation(work: Work, values: dict[str, str], *, markdown: bool = False) -> str | None:
    title_id = work.meta["title_block"]
    if title_id in values:
        block = next(b for b in work.blocks if b.id == title_id)
        return restore(block, values[title_id], escape_markdown=markdown)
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


def render_markdown(work: Work, values: dict[str, str], *, include_backmatter: bool = False) -> str:
    source = work.meta["source"]
    title = work.meta["title"]
    title_zh = clean_title(_title_translation(work, values))
    origin = f"https://arxiv.org/abs/{source['locator']}" if source["kind"] == "arxiv" else Path(source["locator"]).name
    props = {"title": title} if title else {}
    props.update(source=origin, extraction=source["extraction"], note_type="paper-translation")
    if aliases := list(dict.fromkeys(alias for alias in (title, title_zh) if alias)):
        props["aliases"] = aliases
    if title_zh:
        props["title_zh"] = title_zh
    props["cssclasses"] = ["paper2obs-columns"]
    parts = ["---\n", *(f"{k}: {json.dumps(v, ensure_ascii=False)}\n" for k, v in props.items()), "tags: [paper]\n---\n\n"]
    lines = work.lines
    hidden = [] if include_backmatter else backmatter_ranges(work)
    if TABLE_CONTEXT in work.markdown or PDF_REFERENCES_END in work.markdown:
        hidden.extend(t.map for t in MD.parse(work.markdown) if t.type == "html_block" and t.map
                      and (t.content.startswith(TABLE_CONTEXT) or t.content.strip() == PDF_REFERENCES_END))
    for start, end in hidden:
        lines[start:end] = [""] * (end - start)  # Keep original line indexes for reinsertion.
    cursor = 0
    for block in work.blocks:
        if not lines[block.start]:
            continue
        parts.extend(lines[cursor:block.start])
        zh = restore(block, values[block.id])
        if block.kind == "heading":
            parts.append(_column_heading(block, zh))
        else:
            parts.append(_column_pair(block, lines[block.start], zh))
            if block.end < len(lines) and lines[block.end].strip():
                parts.append("\n")
        cursor = block.end
    parts.extend(lines[cursor:])
    return "".join(parts)


def _check_workspace(work: Work) -> bool:
    """Refuse legacy or unconverted workspaces; report whether the note will carry attachments."""
    has_assets = ASSET_LINK.search(work.markdown) is not None
    legacy = work.meta.get("visuals") != VISUAL_MODE and (has_assets or "复杂表格见原文" in work.markdown)
    table = any(t.type == "table_open" or (t.type == "html_block" and re.search(r"<table\b", t.content, re.I))
                for t in MD.parse(work.markdown))
    if legacy or table:
        raise PaperError("工作区仍含旧版图表或未转换的表格，请从原文重新 prepare 到新工作区；旧译文不受影响。")
    return has_assets


def destination(work: Work, out_dir: Path, *, name: str | None = None, method: str | None = None,
                values: dict[str, str] | None = None) -> tuple[Path | None, Path | None]:
    has_assets = _check_workspace(work)
    out_dir = out_dir.expanduser().resolve()
    method_stem = _note_stem(method, option="--method") if method is not None else None
    stem = _note_stem(name, option="--name") if name is not None else None
    if stem is None and (values is not None or not work.meta["title_block"]):
        title = _default_note_title(work, values or {})
        stem = _note_stem(f"{method_stem}：{title}" if method_stem else title)
    # An explicit method is known even when a translated title is not yet available.
    asset_stem = method_stem or stem
    note = out_dir / f"{stem}.md" if stem else None
    attachments = out_dir / f"{asset_stem}.assets" if asset_stem else None
    for target in (note, attachments if has_assets else None):
        if target is not None and (target.exists() or target.is_symlink()):
            raise PaperError(f"输出已存在，不会覆盖笔记或附件：{target}")
    return note, attachments


def preflight(work: Work, out_dir: Path, *, name: str | None = None, method: str | None = None) -> list[Path]:
    """Check what is already known before paid translation; return predicted note conflicts.

    The final note name depends on the translated title, so a conflict predicted from the
    untranslated title is reported to the caller instead of raised; render still refuses to
    overwrite anything.
    """
    has_assets = _check_workspace(work)
    out_dir = out_dir.expanduser().resolve()
    method_stem = _note_stem(method, option="--method") if method is not None else None
    if method_stem and has_assets:
        attachments = out_dir / f"{method_stem}.assets"
        if attachments.exists() or attachments.is_symlink():
            raise PaperError(f"输出已存在，不会覆盖笔记或附件：{attachments}")
    if name is not None:
        note = out_dir / f"{_note_stem(name, option='--name')}.md"
        if note.exists() or note.is_symlink():
            raise PaperError(f"输出已存在，不会覆盖笔记或附件：{note}")
        return []
    if not work.meta["title"]:
        raise PaperError("未识别到可用的论文题名，请用 --name 指定完整笔记名称。")
    title = work.meta["title"]
    predicted = out_dir / f"{_note_stem(f'{method_stem}：{title}' if method_stem else title)}.md"
    return [predicted] if predicted.exists() or predicted.is_symlink() else []


def _publish(temp: Path, note: Path, markdown: str) -> None:
    """Publish without a race that could overwrite an existing note."""
    try:
        os.link(temp, note)
    except FileExistsError:
        raise
    except OSError as exc:
        if exc.errno not in {errno.ENOTSUP, errno.EOPNOTSUPP, errno.ENOSYS, errno.EPERM}:
            raise
        # Some network and cloud mounts reject hard links; exclusive create keeps the same guarantee.
        with open(note, "x", encoding="utf-8") as f:
            f.write(markdown)


def render(work: Work, out_dir: Path, *, name: str | None = None, method: str | None = None,
           include_backmatter: bool = False) -> tuple[Path, Path | None]:
    report = status(work)
    if not report.ok:
        missing = ", ".join(report.missing[:10])
        detail = "；".join(report.errors[:4])
        raise PaperError(f"质检未通过，不写入 Vault。缺译 {len(report.missing)} 块（{missing}）。{detail}")
    note, attachments = destination(work, out_dir, name=name, method=method, values=report.values)
    if note is None or attachments is None:
        raise PaperError("无法确定输出路径，请用 --name 指定完整笔记名称。")
    markdown = render_markdown(work, report.values, include_backmatter=include_backmatter)
    assets = work.path / "assets"
    files = sorted({assets / m[2] for m in ASSET_LINK.finditer(markdown)})
    folder = _LINK_UNSAFE.sub(lambda match: quote(match[0], safe=""), attachments.name)
    markdown = ASSET_LINK.sub(rf"\g<1>./{folder}/\g<2>", markdown)
    for file in files:
        if not file.is_file() or file.is_symlink():
            raise PaperError(f"原文引用的附件不存在或不可用：{file}")
    note.parent.mkdir(parents=True, exist_ok=True)
    copied = False
    temp = None
    try:
        with NamedTemporaryFile("w", encoding="utf-8", dir=note.parent, delete=False) as f:
            temp = Path(f.name)
            f.write(markdown)
        os.chmod(temp, 0o644)
        if files:
            attachments.mkdir()
            copied = True
            for file in files:
                shutil.copy2(file, attachments / file.name)
        _publish(temp, note, markdown)
    except OSError as exc:
        if copied:
            shutil.rmtree(attachments)
        if isinstance(exc, FileExistsError):
            raise PaperError(f"输出已存在，不会覆盖笔记：{note}") from exc
        raise PaperError(f"无法发布笔记：{exc}") from exc
    finally:
        if temp is not None:
            temp.unlink(missing_ok=True)
    return note, attachments if copied else None
