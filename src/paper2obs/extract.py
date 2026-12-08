"""Extract source Markdown and local figures; never ask a model to parse a PDF."""

from contextlib import ExitStack, redirect_stdout
from dataclasses import dataclass, field
from hashlib import sha256
from html import escape
from http.client import HTTPException
from inspect import signature
from pathlib import Path
import re
import shutil
import sys
from urllib.parse import unquote, urljoin, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from bs4 import BeautifulSoup, Comment, NavigableString
from markdownify import MarkdownConverter

from . import PaperError
from .visuals import (PDF_REFERENCES_END, TABLE_CONTEXT, TableIndex, caption_key, match_caption, page_captions,
                      prepare_local_visuals, save_visual, visual_region)

ARXIV_ID = re.compile(r"(?:\d{4}\.\d{4,5}|[a-z][a-z.\-]*/\d{7})(?:v[1-9]\d*)?", re.I)
ARXIV_HOSTS = {"arxiv.org", "www.arxiv.org", "export.arxiv.org", "static.arxiv.org"}
PDF_SECTION = re.compile(r"^\*\*(\d+(?:\.\d+)*\.?)\*\*\s+\*\*([^*]+)\*\*$")
PDF_NAMED_SECTION = re.compile(r"^\*\*(Abstract|References|Bibliography|Acknowledg(?:e)?ments)\*\*$", re.I)
PDF_ATX = re.compile(r"^(#{1,6})[ \t]+(.+)$")
PDF_COMMON_SECTION = re.compile(r"(?:abstract|introduction|background|related work|materials and methods|methods?|"
                                r"methodology|results|discussion|conclusions?|references|bibliography|"
                                r"literature cited|acknowledg(?:e)?ments?)\s*[:：]?", re.I)
PDF_REFERENCES_HEADING = re.compile(r"^#{1,6}[ \t]+(?:\d+(?:\.\d+)*\.?[ \t]+)?"
                                    r"(?:\*\*)?(?:references|bibliography|literature cited|参考文献)"
                                    r"[ \t]*[:：]?(?:\*\*)?[ \t]*$", re.I | re.M)


@dataclass
class Extraction:
    markdown: str
    kind: str
    page_ranges: list[tuple[int, int, int]] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    title: str | None = None
    resolved_locator: str | None = None
    input_sha256: str | None = None


def arxiv_id(value: str) -> str | None:
    value = value.strip()
    if value.lower().startswith("arxiv:"):
        value = value[6:].strip()
    url = urlsplit(value)
    if url.scheme in {"https", "http"} and url.hostname in ARXIV_HOSTS:
        parts = unquote(url.path).strip("/").split("/", 1)
        if len(parts) != 2 or parts[0] not in {"abs", "pdf", "html", "src", "e-print"}:
            return None
        value = parts[1].removesuffix(".pdf")
    return value if ARXIV_ID.fullmatch(value) else None


def versioned_arxiv_id(value: str) -> str | None:
    aid = arxiv_id(value)
    return aid if aid and re.search(r"v[1-9]\d*$", aid) else None


def file_sha256(path: Path) -> str:
    digest = sha256()
    with path.open("rb") as file:
        for chunk in iter(lambda: file.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def source_locator(value: str) -> tuple[str, str]:
    path = Path(value).expanduser()
    if path.is_file():
        if path.suffix.lower() != ".pdf":
            raise PaperError("本地输入必须是 PDF 文件。")
        return "pdf", str(path.resolve())
    aid = arxiv_id(value)
    if aid:
        return "arxiv", aid
    raise PaperError(f"输入不是有效的 arXiv 链接／ID 或已存在的 PDF：{value}")


def safe_slug(value: str) -> str:
    return (re.sub(r"[^\w.\-]+", "-", value).strip(".-_") or "paper")[:100]


def slug_for(source: tuple[str, str]) -> str:
    kind, locator = source
    return safe_slug(locator if kind == "arxiv" else Path(locator).stem)


def _trusted_url(url: str) -> bool:
    parts = urlsplit(url)
    return parts.scheme == "https" and parts.hostname in ARXIV_HOSTS and not parts.username


class _ArxivRedirects(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not _trusted_url(newurl):
            raise PaperError(f"arXiv 响应重定向到了非预期站点：{newurl}")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def fetch(url: str, limit: int = 50 * 1024 * 1024) -> tuple[bytes, str]:
    if not _trusted_url(url):
        raise PaperError(f"不是受支持的 arXiv 资源地址：{url}")
    req = Request(url, headers={"User-Agent": "paper2obs/0.1 (arXiv document import)"})
    try:
        with build_opener(_ArxivRedirects()).open(req, timeout=15) as resp:
            data = resp.read(limit + 1)
            if len(data) > limit:
                raise PaperError(f"arXiv 资源超出大小限制：{url}")
            return data, resp.geturl()
    except (HTTPException, OSError) as exc:
        raise PaperError(f"无法获取 {url}：{exc}") from exc


class _PaperMarkdown(MarkdownConverter):
    def convert_figcaption(self, el, text, parent_tags):
        return f"\n\n{text.strip()}\n\n" if text.strip() else ""

def _latex(math) -> str:
    annotation = math.select_one('annotation[encoding="application/x-tex" i]')
    tex = (annotation.get_text() if annotation else math.get("alttext", "")).strip()
    for start, end in [(r"\(", r"\)"), (r"\[", r"\]"), ("$$", "$$"), ("$", "$")]:
        if len(tex) >= len(start) + len(end) and tex.startswith(start) and tex.endswith(end):
            return tex[len(start):-len(end)].strip()
    return tex


def _absolute_link(href: str, url: str, asset_base: str) -> str | None:
    try:
        target = urljoin(url if href.startswith("#") else asset_base, href)
        if urlsplit(target).scheme in {"https", "http", "mailto"}:
            return target.replace(" ", "%20").replace("(", "%28").replace(")", "%29")
    except ValueError:
        pass
    return None


def _table_text(table, *, include_math=True) -> str:
    return "\n".join(" | ".join(" ".join(str(s).strip() for s in cell.find_all(string=True)
                                        if not isinstance(s, Comment) and not s.find_parent(
                                            ["annotation", "annotation-xml"] + ([] if include_math else ["math"])))
                               for cell in row.find_all(["td", "th"], recursive=False))
                     for row in table.find_all("tr") if row.find_parent("table") is table)


def _pdf_version(url: str, asset_base: str, article, canonical: str | None) -> str | None:
    aid = arxiv_id(url)
    if not aid or re.search(r"v[1-9]\d*$", aid):
        return aid
    version = re.compile(rf"(?:^|/)({re.escape(aid)}v[1-9]\d*)(?=/|$)")
    versions = set()
    evidence = [asset_base, *(image["src"] for image in article.find_all("img", src=True))]
    if canonical:
        try:
            evidence.append(urljoin(url, canonical))
        except ValueError:
            pass
    for href in evidence:
        try:
            link = urljoin(asset_base, href)
            if _trusted_url(link) and (match := version.search(urlsplit(link).path)):
                versions.add(match[1])
        except ValueError:
            continue
    return versions.pop() if len(versions) == 1 else aid


def _unmatched_visual(node, kind: str, number: str, context: str, url: str, asset_base: str,
                      warnings: list[str]) -> str:
    """Keep the arXiv HTML image when the original PDF region cannot be located."""
    label = ("表" if kind == "table" else "图") + " " + (number or "（无编号）")
    links = [link for image in node.find_all("img", src=True)
             if (link := _absolute_link(image["src"], url, asset_base))]
    if links:
        warnings.append(f"{label} 未能在配套原文 PDF 中可靠定位，已保留 arXiv HTML 原图链接（非原 PDF 截图）。")
        result = "\n\n".join(f"![{label}（HTML 原图）]({link})" for link in links)
    else:
        warnings.append(f"{label} 未能在配套原文 PDF 中可靠定位，未生成猜测截图。")
        result = "［未能定位原文图表截图］"
    if context.strip():
        result += f"\n\n{TABLE_CONTEXT}{escape(context.strip(), quote=False)}\n-->"
    return result


def _html_visuals(article, url: str, asset_base: str, assets: Path, warnings: list[str], insert,
                  aid: str | None) -> None:
    items = []
    for node in article.find_all(["figure", "table"]):
        if node.find_parent(["figure", "table"]):
            continue
        table = node if node.name == "table" else node.find("table")
        cap = node.find(["figcaption", "caption"], recursive=False)
        if cap is None and table is not None and table is not node:
            cap = table.find("caption", recursive=False)
        label = cap.get_text(" ", strip=True) if cap else ""
        key = caption_key(label)
        is_table = key[0] == "table" if key else table is not None
        if node.name == "table" and not node.get_text(strip=True) and not node.find(["math", "img"]):
            node.decompose()
            continue
        items.append((node, cap, label, table if is_table else None, "table" if is_table else "figure"))
    if not items:
        return

    import pymupdf

    with ExitStack() as stack, redirect_stdout(sys.stderr):
        pdf = None
        indexed = []
        if aid:
            try:
                raw, pdf_url = fetch(f"https://arxiv.org/pdf/{aid}")
                _check_arxiv_version(aid, versioned_arxiv_id(pdf_url))
                if not raw.startswith(b"%PDF-"):
                    raise PaperError("配套链接未返回 PDF")
                pdf = stack.enter_context(pymupdf.open(stream=raw, filetype="pdf"))
                if pdf.needs_pass:
                    raise PaperError("配套 PDF 需要密码")
                indexed = [c for page in pdf for c in page_captions(page)]
            except (PaperError, RuntimeError, ValueError, OSError) as exc:
                pdf = None
                warnings.append(f"无法读取配套原文 PDF：{exc}")
        table_index = TableIndex(pdf) if pdf is not None else None
        for serial, (node, cap, label, table, kind) in enumerate(items, 1):
            context = _table_text(table) if table is not None else ""
            wanted = _table_text(table, include_math=False) if table is not None else ""
            key = caption_key(label)
            number = key[1] if key else ""
            heading = ("表" if kind == "table" else "图") + " " + (number or "（无编号）")
            result = ""
            if pdf is not None:
                try:
                    caption = match_caption(pdf, indexed, label)
                    if caption is not None:
                        page = pdf[caption.page]
                        boxes = table_index.boxes(page) if kind == "table" else None
                        box = visual_region(page, caption, indexed, wanted, table_boxes=boxes)
                        result = save_visual(page, box, assets, serial, kind, number, context)
                        if box is None:
                            warnings.append(f"{heading} 边界无法可靠裁剪，保留原 PDF 第 {page.number + 1} 页截图。")
                    elif not key and wanted and (match := table_index.match(wanted)):
                        page_no, box = match
                        result = save_visual(pdf[page_no], box, assets, serial, kind, context=context)
                except (RuntimeError, ValueError, OSError) as exc:
                    warnings.append(f"{heading} 截图失败：{exc}")
            if not result:
                result = _unmatched_visual(node, kind, number, context, url, asset_base, warnings)
            if cap is not None:
                cap.extract()
                if cap.name == "caption":
                    cap.name = "p"
                if kind == "table":
                    node.insert_before(cap)
                else:
                    node.insert_after(cap)
            insert(node, f"\n\n{result}\n\n")


def _check_arxiv_version(requested: str, resolved: str | None) -> str | None:
    pinned = versioned_arxiv_id(requested)
    if pinned and resolved and pinned.casefold() != resolved.casefold():
        raise PaperError(f"arXiv 返回了不同版本：请求 {pinned}，实际 {resolved}。")
    return resolved or pinned


def html_to_markdown(html: bytes, url: str, assets: Path, *, requested: str | None = None) -> Extraction:
    soup = BeautifulSoup(html, "html.parser", from_encoding="utf-8")
    article = soup.select_one("article.ltx_document, .ltx_document, article")
    if article is None or not article.select_one("p") or len(article.get_text(" ", strip=True)) < 100:
        raise PaperError("arXiv 未返回可用的 HTML 正文。")
    base = soup.find("base", href=True)
    asset_base = urljoin(url, base["href"]) if base else url
    canonical = soup.find("link", rel="canonical", href=True)
    aid = _pdf_version(url, asset_base, article, canonical["href"] if canonical else None)
    resolved = _check_arxiv_version(requested or "", versioned_arxiv_id(aid or ""))
    warnings = []
    for unwanted in article.select("script, style, nav, noscript, iframe, .ltx_page_footer, .ltx_dates"):
        unwanted.decompose()
    for abstract_title in article.select(".ltx_title_abstract"):
        abstract_title.name = "h2"
    for ref_title in article.select(".ltx_title_bibliography, .ltx_title_bib"):
        ref_title.name = "h2"
    for label in article.select("li > .ltx_tag_item"):
        if re.fullmatch(r"[•◦▪–-]|\d+[.)]", label.get_text(strip=True)):
            label.decompose()  # the Markdown list will supply its own marker

    # Let the HTML converter handle prose and structure, but not interpret TeX.
    inserts: dict[str, str] = {}
    existing_html = str(article)

    def insert(node, text):
        key = f"PAPER2OBSMATH{len(inserts):06d}END"
        while key in existing_html:
            key += "X"
        inserts[key] = text
        node.replace_with(NavigableString(key))

    for equation in article.select("table.ltx_equation, table.ltx_equationgroup"):
        if equation.parent is None or equation.find_parent("table"):
            continue
        formulas = equation.find_all("math")
        parts = []
        for math in formulas:
            if math.find_parent("table") is not equation:
                continue
            tex = _latex(math)
            if tex:
                row = math.find_parent("tr")
                tag = row.select_one(".ltx_tag_equation") if row else None
                label = tag.get_text(strip=True).strip("()") if tag else ""
                if re.fullmatch(r"[\w.\-]+", label) and r"\tag{" not in tex:
                    tex += rf" \tag{{{label}}}"
                parts.append(f"$$\n{tex}\n$$")
        if parts and len(parts) == len(formulas):
            insert(equation, "\n\n" + "\n\n".join(parts) + "\n\n")

    _html_visuals(article, url, asset_base, assets, warnings, insert, resolved or aid)

    # LaTeXML sometimes emits code/listings as spans instead of <pre>.
    for listing in article.select(".ltx_listing"):
        rows = listing.select(".ltx_listingline")
        if not rows:
            continue
        code = "\n".join(row.get_text().rstrip("\n") for row in rows).replace("\xa0", " ")
        fence = "`" * max(3, max(map(len, re.findall(r"`+", code)), default=0) + 1)
        language = next((c.removeprefix("ltx_lst_language_") for c in listing.get("class", [])
                         if re.fullmatch(r"ltx_lst_language_[a-zA-Z0-9_+-]+", c)), "")
        insert(listing, f"\n\n{fence}{language}\n{code}\n{fence}\n\n")

    for math in article.find_all("math"):
        tex = _latex(math)
        if not tex:
            fragment = "#" + math["id"] if math.get("id") else ""
            insert(math, f"[公式见原文]({url}{fragment})")
            warnings.append("个别 HTML 公式无可用 TeX，已保留原文链接。")
        elif math.get("display") == "block" and not math.find_parent("table"):
            insert(math, f"\n\n$$\n{tex}\n$$\n\n")
        else:
            tex = " ".join(tex.splitlines())
            if math.find_parent("table"):
                tex = re.sub(r"(?<!\\)\|", r"\|", tex)
            insert(math, f"${tex}$")

    for link in article.find_all("a", href=True):
        if href := _absolute_link(link["href"], url, asset_base):
            link["href"] = href
        else:
            link.unwrap()

    # Images left outside figures and tables stay in the note, so they need absolute sources.
    for image in article.find_all("img", src=True):
        if src := _absolute_link(image["src"], url, asset_base):
            image["src"] = src

    converter = _PaperMarkdown(heading_style="ATX", bullets="-")
    markdown = converter.convert_soup(article).strip()
    if inserts:
        placeholders = re.compile("|".join(inserts))
        markdown = placeholders.sub(lambda match: inserts[match[0]], markdown)
    if not markdown:
        raise PaperError("HTML 没有可用的 Markdown 正文。")
    citation_title = soup.find("meta", attrs={"name": "citation_title"})
    title = citation_title.get("content") if citation_title else None
    return Extraction(markdown, "arxiv-html", warnings=list(dict.fromkeys(warnings)), title=title,
                      resolved_locator=resolved)


def _pdf_headings(text: str, first_page: bool, metadata_title: str | None = None) -> str:
    result = []
    fence = None
    title_found = False
    metadata = " ".join((metadata_title or "").split()).casefold()
    for line in text.split("\n"):
        if marker := re.match(r"^\s*(`{3,}|~{3,})", line):
            tag = marker[1]
            if not fence:
                fence = tag
            elif tag.startswith(fence):
                fence = None
        elif not fence:
            if match := PDF_SECTION.fullmatch(line.strip()):
                level = min(6, 2 + match[1].rstrip(".").count("."))
                line = f"{'#' * level} {match[1]} {match[2]}"
            elif match := PDF_NAMED_SECTION.fullmatch(line.strip()):
                line = f"## {match[1]}"
            elif first_page and (match := PDF_ATX.fullmatch(line.strip())):
                prefix, label = match.groups()
                plain = " ".join(label.strip("* ").split())
                if not title_found and plain and plain.casefold() == metadata:
                    line = f"# {label}"
                    title_found = True
                elif prefix == "#":
                    if title_found or PDF_COMMON_SECTION.fullmatch(plain):
                        line = f"## {label}"
                    else:
                        title_found = True
        result.append(line)
    return "\n".join(result)


def pdf_to_markdown(path: Path, assets: Path) -> Extraction:
    # PyMuPDF4LLM can print optional layout hints on import/conversion.
    with redirect_stdout(sys.stderr):
        import pymupdf
        import pymupdf4llm

        try:
            with ExitStack() as stack:
                doc = stack.enter_context(pymupdf.open(path))
                if not doc.is_pdf or doc.needs_pass:
                    raise PaperError("输入不是可读取的 PDF，或 PDF 需要密码。")
                title = (doc.metadata or {}).get("title")
                has_text = [bool(re.search(r"\w", page.get_text())) for page in doc]
                if not any(has_text):
                    raise PaperError("PDF 没有可读取的文本层，可能是扫描件。请先做 OCR 再导入。")
                warnings = ["PDF 版面、图表和公式是尽力提取；复杂公式请与原 PDF 核对。"]
                captions = [page_captions(page) for page in doc]
                text_doc, markers, full_pages = prepare_local_visuals(doc, stack, assets, warnings, captions)
                fn = pymupdf4llm.to_markdown
                options = dict(page_chunks=True, write_images=True, image_path=str(assets), show_progress=False)
                supported = signature(fn).parameters
                for k, v in {"use_ocr": False, "header": False, "footer": False, "page_separators": False,
                             "filename": "paper", "table_strategy": None}.items():
                    if k in supported:
                        options[k] = v
                pages = fn(text_doc, **options)
        except (RuntimeError, ValueError, OSError) as exc:
            raise PaperError(f"无法解析 PDF：{exc}") from exc

    chunks, ranges = [], []
    line = 0
    in_refs = False
    for index, page in enumerate(pages, 1):
        text = page.get("text", "").replace(assets.as_posix() + "/", "./assets/")
        if fallback := full_pages.get(index - 1):
            # The full original page already contains those graphics.
            text = re.sub(r"(?m)^[ \t]*!\[[^\n]*\]\(\./assets/[^\n]+\)[ \t]*$", "", text)
            text += f"\n\n{fallback}\n"
        for marker, image in markers.get(index - 1, {}).items():
            anchored = rf"(?m)^[ \t]*(?:#{1,6}[ \t]+)?(?:\*\*)?{marker}(?:\*\*)?[ \t]*$"
            text, n = re.subn(anchored, lambda _: f"\n\n{image}\n\n", text, count=1)
            if not n and marker in text:
                text = text.replace(marker, f"\n\n{image}\n\n", 1)
            elif not n:
                text += f"\n\n{image}\n"
                warnings.append(f"PDF 第 {index} 页的截图锚点未保留，截图附在该页提取内容之后。")
        text = _pdf_headings(re.sub(r"\n-{4,}\s*$", "", text).strip(), index == 1, title)
        if PDF_REFERENCES_HEADING.search(text):
            in_refs = True
        elif in_refs and captions[index - 1]:
            # An unbookmarked aftermatter page can still have an explicit figure/table caption.
            text = f"{PDF_REFERENCES_END}\n\n{text}"
            in_refs = False
        if not has_text[index - 1]:
            warnings.append(f"PDF 第 {index} 页没有文本层，未对该页运行 OCR。")
        if not text:
            continue
        end = line + len(text.split("\n"))
        chunks.append(text)
        ranges.append((line, end, index))
        line = end + 1
    if not chunks:
        raise PaperError("PDF 提取结果为空，无法生成译稿。")
    return Extraction("\n\n".join(chunks), "pdf", ranges, warnings, title=title)


def extract_input(source: tuple[str, str], work: Path) -> Extraction:
    kind, locator = source
    assets = work / "assets"
    assets.mkdir()
    if kind == "pdf":
        path = Path(locator)
        digest = file_sha256(path)
        result = pdf_to_markdown(path, assets)
        result.input_sha256 = digest
        return result
    html_url = f"https://arxiv.org/html/{locator}"
    try:
        raw, resolved_url = fetch(html_url)
        return html_to_markdown(raw, resolved_url, assets, requested=locator)
    except PaperError as cause:
        shutil.rmtree(assets)
        assets.mkdir()
        raw, resolved_url = fetch(f"https://arxiv.org/pdf/{locator}")
        resolved = _check_arxiv_version(locator, versioned_arxiv_id(resolved_url))
        if not raw.startswith(b"%PDF-"):
            raise PaperError(f"arXiv HTML 不可用，且 PDF 链接未返回 PDF。{cause}") from cause
        original = work / "original.pdf"
        original.write_bytes(raw)
        result = pdf_to_markdown(original, assets)
        result.kind = "arxiv-pdf"
        result.resolved_locator = resolved
        result.warnings.insert(0, f"arXiv HTML 不可用，已回退到 PDF：{cause}")
        return result
