"""Extract source Markdown and local figures; never ask a model to parse a PDF."""

from contextlib import redirect_stdout
from dataclasses import dataclass, field
from inspect import signature
from pathlib import Path
import re
import shutil
import sys
from urllib.error import HTTPError, URLError
from urllib.parse import unquote, urljoin, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from bs4 import BeautifulSoup, NavigableString
from markdownify import MarkdownConverter

from . import PaperError

ARXIV_ID = re.compile(r"(?:\d{4}\.\d{4,5}|[a-z][a-z.\-]*/\d{7})(?:v[1-9]\d*)?", re.I)
ARXIV_HOSTS = {"arxiv.org", "www.arxiv.org", "export.arxiv.org", "static.arxiv.org"}
IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".svg", ".webp", ".gif"}
PDF_SECTION = re.compile(r"^\*\*(\d+(?:\.\d+)*\.?)\*\*\s+\*\*([^*]+)\*\*$")
PDF_NAMED_SECTION = re.compile(r"^\*\*(Abstract|References|Bibliography|Acknowledg(?:e)?ments)\*\*$", re.I)


@dataclass
class Extraction:
    markdown: str
    kind: str
    page_ranges: list[tuple[int, int, int]] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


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
    except (HTTPError, URLError, OSError) as exc:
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


def html_to_markdown(html: bytes, url: str, assets: Path) -> Extraction:
    soup = BeautifulSoup(html, "html.parser", from_encoding="utf-8")
    article = soup.select_one("article.ltx_document, .ltx_document, article")
    if article is None or not article.select_one("p") or len(article.get_text(" ", strip=True)) < 100:
        raise PaperError("arXiv 未返回可用的 HTML 正文。")
    base = soup.find("base", href=True)
    asset_base = urljoin(url, base["href"]) if base else url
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
    existing_text = article.get_text()

    def insert(node, text):
        key = f"PAPER2OBSMATH{len(inserts):06d}END"
        while key in existing_text:
            key += "X"
        inserts[key] = text
        node.replace_with(NavigableString(key))

    # LaTeXML sometimes emits code/listings as spans instead of <pre>.
    for listing in article.select(".ltx_listing"):
        if listing.parent is None:
            continue
        rows = listing.select(".ltx_listingline")
        if not rows:
            continue
        code = "\n".join(row.get_text().rstrip("\n") for row in rows).replace("\xa0", " ")
        fence = "`" * max(3, max(map(len, re.findall(r"`+", code)), default=0) + 1)
        language = next((c.removeprefix("ltx_lst_language_") for c in listing.get("class", [])
                         if re.fullmatch(r"ltx_lst_language_[a-zA-Z0-9_+-]+", c)), "")
        insert(listing, f"\n\n{fence}{language}\n{code}\n{fence}\n\n")

    for equation in article.select("table.ltx_equation, table.ltx_equationgroup"):
        if equation.parent is None:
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

    # A Markdown table cannot represent row/column spans reliably.
    for table in article.find_all("table"):
        if table.parent is None:
            continue
        if not table.get_text(strip=True) and not table.find("img"):
            table.decompose()
            continue
        has_spans = any(c.get("colspan", "1") != "1" or c.get("rowspan", "1") != "1"
                        for c in table.find_all(["td", "th"]))
        if has_spans or table.find("table"):
            if caption := table.find("caption", recursive=False):
                caption.name = "p"
                table.insert_before(caption.extract())
            anchor = table.get("id") or (table.parent or {}).get("id")
            p = soup.new_tag("p")
            a = soup.new_tag("a", href=url + (f"#{anchor}" if anchor else ""))
            a.string = "复杂表格见原文"
            p.append(a)
            table.replace_with(p)
            warnings.append("合并单元格或嵌套表格无法可靠转为 Markdown，已保留原文链接。")
        elif caption := table.find("caption", recursive=False):
            caption.name = "p"
            table.insert_before(caption.extract())

    for link in article.find_all("a", href=True):
        href = urljoin(url if link["href"].startswith("#") else asset_base, link["href"])
        if urlsplit(href).scheme in {"https", "http", "mailto"}:
            link["href"] = href.replace(" ", "%20").replace("(", "%28").replace(")", "%29")
        else:
            link.unwrap()

    downloaded: dict[str, str | None] = {}
    for image in article.find_all("img"):
        remote = urljoin(asset_base, image.get("src", ""))
        ext = Path(unquote(urlsplit(remote).path)).suffix.lower()
        if ext in IMAGE_EXTS and remote not in downloaded and _trusted_url(remote):
            try:
                data, _ = fetch(remote, limit=20 * 1024 * 1024)
                if data.lstrip().lower().startswith((b"<!doctype html", b"<html")):
                    raise PaperError("图片地址返回 HTML")
                name = f"figure-{len(downloaded) + 1:03d}{ext}"
                (assets / name).write_bytes(data)
                downloaded[remote] = f"./assets/{name}"
            except PaperError:
                downloaded[remote] = None
        if local := downloaded.get(remote):
            image["src"] = local
            image["alt"] = f"Figure {Path(local).stem.rsplit('-', 1)[-1]}"
        else:
            image.replace_with(NavigableString(" [图片见原文] "))
            warnings.append("部分图片未能保存为本地附件，已标明见原文。")

    converter = _PaperMarkdown(heading_style="ATX", bullets="-", table_infer_header=True,
                               keep_inline_images_in=["p", "a", "td", "th", "figcaption"])
    markdown = converter.convert_soup(article).strip()
    for key, value in inserts.items():
        markdown = markdown.replace(key, value)
    if not markdown:
        raise PaperError("HTML 没有可用的 Markdown 正文。")
    return Extraction(markdown, "arxiv-html", warnings=list(dict.fromkeys(warnings)))


def _pdf_headings(text: str, first_page: bool) -> str:
    result = []
    fence = None
    title_found = False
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
            elif first_page and not title_found and re.match(r"^#{1,2}\s+\*\*[^*]+\*\*\s*$", line):
                line = "# " + line.lstrip("# ")
                title_found = True
        result.append(line)
    return "\n".join(result)


def pdf_to_markdown(path: Path, assets: Path) -> Extraction:
    # PyMuPDF4LLM can print optional layout hints on import/conversion.
    with redirect_stdout(sys.stderr):
        import pymupdf
        import pymupdf4llm

        try:
            with pymupdf.open(path) as doc:
                if not doc.is_pdf or doc.needs_pass:
                    raise PaperError("输入不是可读取的 PDF，或 PDF 需要密码。")
                has_text = [bool(re.search(r"\w", page.get_text())) for page in doc]
                if not any(has_text):
                    raise PaperError("PDF 没有可读取的文本层，可能是扫描件。请先做 OCR 再导入。")
                fn = pymupdf4llm.to_markdown
                options = dict(page_chunks=True, write_images=True, image_path=str(assets), show_progress=False)
                supported = signature(fn).parameters
                for k, v in {"use_ocr": False, "header": False, "footer": False, "page_separators": False,
                             "filename": "paper"}.items():
                    if k in supported:
                        options[k] = v
                pages = fn(doc, **options)
        except (RuntimeError, ValueError, OSError) as exc:
            raise PaperError(f"无法解析 PDF：{exc}") from exc

    chunks, ranges = [], []
    line = 0
    warnings = ["PDF 版面、图表和公式是尽力提取；复杂公式请与原 PDF 核对。"]
    for index, page in enumerate(pages, 1):
        text = page.get("text", "").replace(assets.as_posix() + "/", "./assets/")
        text = _pdf_headings(re.sub(r"\n-{4,}\s*$", "", text).strip(), index == 1)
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
    return Extraction("\n\n".join(chunks), "pdf", ranges, warnings)


def extract_input(source: tuple[str, str], work: Path) -> Extraction:
    kind, locator = source
    assets = work / "assets"
    assets.mkdir()
    if kind == "pdf":
        return pdf_to_markdown(Path(locator), assets)
    html_url = f"https://arxiv.org/html/{locator}"
    try:
        raw, resolved_url = fetch(html_url)
        return html_to_markdown(raw, resolved_url, assets)
    except PaperError as cause:
        shutil.rmtree(assets)
        assets.mkdir()
        raw, _ = fetch(f"https://arxiv.org/pdf/{locator}")
        if not raw.startswith(b"%PDF-"):
            raise PaperError(f"arXiv HTML 不可用，且 PDF 链接未返回 PDF。{cause}") from cause
        original = work / "original.pdf"
        original.write_bytes(raw)
        result = pdf_to_markdown(original, assets)
        result.kind = "arxiv-pdf"
        result.warnings.insert(0, f"arXiv HTML 不可用，已回退到 PDF：{cause}")
        return result
