"""Render Markdown deterministically; emit no final note until all targets pass checks."""

import json
import os
from pathlib import Path
import re
import shutil
from tempfile import NamedTemporaryFile

from . import PaperError
from .extract import safe_slug
from .protocol import restore, status
from .work import Work

ASSET_LINK = re.compile(r"(\]\()\./assets/([^/()\s]+)(?=\s|\))")


def render_markdown(work: Work, values: dict[str, str], slug: str) -> str:
    source = work.meta["source"]
    title = work.meta["title"]
    title_zh = next((restore(b, values[b.id]) for b in work.blocks if b.level == 1), None)
    origin = f"https://arxiv.org/abs/{source['locator']}" if source["kind"] == "arxiv" else Path(source["locator"]).name
    props = {"title": title, "source": origin, "extraction": source["extraction"]}
    if title_zh:
        props["title_zh"] = title_zh
    parts = ["---\n", *(f"{k}: {json.dumps(v, ensure_ascii=False)}\n" for k, v in props.items()), "tags: [paper]\n---\n\n"]
    lines = work.lines
    cursor = 0
    for block in work.blocks:
        parts.extend(lines[cursor:block.start])
        zh = restore(block, values[block.id])
        if block.kind == "heading":
            original = " ".join(block.text.splitlines())
            parts.append(f"{'#' * block.level} {original} · {zh}\n")
        else:
            parts.extend(lines[block.start:block.end])
            parts.append(f"\n{block.indent}{zh}\n")
            if block.end < len(lines) and lines[block.end].strip():
                parts.append("\n")
        cursor = block.end
    parts.extend(lines[cursor:])
    markdown = "".join(parts)
    return ASSET_LINK.sub(rf"\g<1>./{slug}.assets/\g<2>", markdown)


def destination(work: Work, out_dir: Path) -> tuple[Path, Path]:
    out_dir = out_dir.expanduser().resolve()
    slug = safe_slug(work.meta["slug"])
    note, attachments = out_dir / f"{slug}.md", out_dir / f"{slug}.assets"
    if any(path.exists() or path.is_symlink() for path in (note, attachments)):
        raise PaperError(f"输出已存在，不会覆盖笔记或附件：{note} / {attachments}")
    return note, attachments


def render(work: Work, out_dir: Path) -> tuple[Path, Path | None]:
    report = status(work)
    if not report.ok:
        missing = ", ".join(report.missing[:10])
        detail = "；".join(report.errors[:4])
        raise PaperError(f"质检未通过，不写入 Vault。缺译 {len(report.missing)} 块（{missing}）。{detail}")
    note, attachments = destination(work, out_dir)
    assets = work.path / "assets"
    names = sorted({m[2] for m in ASSET_LINK.finditer(work.markdown)})
    files = [assets / name for name in names]
    for file in files:
        if not file.is_file() or file.is_symlink():
            raise PaperError(f"原文引用的附件不存在或不可用：{file}")
    note.parent.mkdir(parents=True, exist_ok=True)
    copied = False
    temp = None
    try:
        with NamedTemporaryFile("w", encoding="utf-8", dir=note.parent, delete=False) as f:
            temp = Path(f.name)
            f.write(render_markdown(work, report.values, note.stem))
        if files:
            attachments.mkdir()
            copied = True
            for file in files:
                shutil.copy2(file, attachments / file.name)
        os.link(temp, note)  # publish without a race that could overwrite an existing note
    except OSError as exc:
        if copied:
            shutil.rmtree(attachments)
        raise PaperError(f"无法发布笔记：{exc}") from exc
    finally:
        if temp is not None:
            temp.unlink(missing_ok=True)
    return note, attachments if copied else None
