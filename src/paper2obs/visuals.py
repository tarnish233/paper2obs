"""Locate illustrations and rasterize the *original* PDF, never a rebuilt table."""

from collections import Counter
from dataclasses import dataclass
from functools import cached_property
from html import escape
from pathlib import Path
import re
import unicodedata

import pymupdf

VISUAL_MODE = "pdf-screenshots"
TABLE_CONTEXT = "<!-- paper2obs:table-context\n"
PDF_REFERENCES_END = "<!-- paper2obs:end-references -->"
_CAPTION = re.compile(r"^(figure|fig\.?|table|tab\.?|图|表)\s*([A-Za-z]?\d+(?:[.\-]\d+)*)\s*(?:[:：.]|$)", re.I)
_WORD = re.compile(r"\d+(?:[.,]\d+)*|[^\W\d_]+")


@dataclass(frozen=True)
class Caption:
    kind: str
    number: str
    text: str
    page: int
    box: pymupdf.Rect


def caption_key(text: str) -> tuple[str, str] | None:
    if match := _CAPTION.match(text.strip()):
        label = match[1].lower()
        return ("figure" if label.startswith("fig") or label == "图" else "table", match[2].upper())
    return None


def page_captions(page: pymupdf.Page) -> list[Caption]:
    found = []
    for block in page.get_text("blocks"):
        text = " ".join(block[4].split())
        if block[6] == 0 and (key := caption_key(text)):
            found.append(Caption(*key, text, page.number, pymupdf.Rect(block[:4])))
    return found


def _words(text: str) -> Counter:
    return Counter(_WORD.findall(unicodedata.normalize("NFKC", text).casefold()))


def _coverage(wanted: Counter, found: Counter) -> float:
    return (wanted & found).total() / max(1, wanted.total())


def match_caption(doc: pymupdf.Document, indexed: list[Caption], text: str) -> Caption | None:
    key = caption_key(text)
    if key is None:
        return None
    words = _words(text)
    matches = [c for c in indexed if (c.kind, c.number) == key and _coverage(words, _words(c.text)) >= 0.72]
    if len(matches) > 1:
        anchor = doc.resolve_names().get(f"{key[0]}.{key[1]}")
        if anchor is not None:
            matches = [c for c in matches if c.page == anchor.get("page")]
    return matches[0] if len(matches) == 1 else None


def _distance(box: pymupdf.Rect, cap: pymupdf.Rect) -> tuple[str, float] | None:
    overlap = min(box.x1, cap.x1) - max(box.x0, cap.x0)
    if overlap < 0.25 * min(box.width, cap.width):
        return None
    if box.y1 <= cap.y0:
        return "above", cap.y0 - box.y1
    if box.y0 >= cap.y1:
        return "below", box.y0 - cap.y1
    return None


def _page_bounds(page: pymupdf.Page) -> pymupdf.Rect:
    return page.rect * page.derotation_matrix


def _graphic_boxes(page: pymupdf.Page) -> list[pymupdf.Rect]:
    images = [pymupdf.Rect(i["bbox"]) for i in page.get_image_info()]
    drawings = page.cluster_drawings(x_tolerance=8, y_tolerance=8)
    bounds = _page_bounds(page)
    return [b for b in (*images, *drawings) if b.width >= 24 and b.height >= 18 and b in bounds]


def _figure_region(page: pymupdf.Page, cap: Caption, other_captions: list[Caption]) -> pymupdf.Rect | None:
    graphics = [b for b in _graphic_boxes(page) if not any(b.intersects(c.box) for c in other_captions)]
    nearby = [(box, *where) for box in graphics if (where := _distance(box, cap.box)) and where[1] <= 45]
    if not nearby:
        return None
    seed, side, _ = min(nearby, key=lambda p: (p[2] + (6 if p[1] == "below" else 0), -p[0].get_area()))
    included = [seed]
    box = pymupdf.Rect(seed)
    max_gap = _page_bounds(page).width / 3
    # A short shared caption need not horizontally overlap every panel.
    for item in graphics:
        if item == seed or max(item.y0, seed.y0) >= min(item.y1, seed.y1):
            continue
        if (side == "above" and item.y1 > cap.box.y0) or (side == "below" and item.y0 < cap.box.y1):
            continue
        if max(item.x0 - seed.x1, seed.x0 - item.x1) > max_gap:
            continue
        if any((distance := _distance(item, c.box)) and distance[1] <= 45 for c in other_captions):
            continue
        joined = box | item
        if not any(joined.intersects(c.box) for c in other_captions):
            included.append(item)
            box = joined
    if len(included) > 1:
        cap_words = _words(cap.text)
        for block in page.get_text("blocks"):
            label = pymupdf.Rect(block[:4])
            words = _words(block[4])
            if (block[6] == 0 and 0 <= box.y0 - label.y1 <= 15 and label.height < 22
                    and label.x0 >= box.x0 - 48 and label.x1 <= box.x1 + 48
                    and words.total() >= 2 and _coverage(words, cap_words) >= 0.9):
                box |= label
    return box


def detected_tables(page: pymupdf.Page) -> list[pymupdf.Rect]:
    result = []
    for table in page.find_tables(strategy="lines_strict").tables:
        if table.row_count >= 2 and table.col_count >= 2:
            box = pymupdf.Rect(table.bbox)
            if table.header.bbox:
                box |= pymupdf.Rect(table.header.bbox)
            # find_tables returns display coordinates, unlike text and drawing extraction.
            result.append(box * page.derotation_matrix)
    return result


def _rule_frames(page: pymupdf.Page) -> list[pymupdf.Rect]:
    groups: list[tuple[float, float, list[float]]] = []
    for drawing in page.get_drawings():
        for item in drawing["items"]:
            if item[0] == "l" and abs(item[1].y - item[2].y) <= 0.5:
                x0, x1 = sorted((item[1].x, item[2].x))
                y = item[1].y
            elif item[0] == "re" and item[1].height <= 2:
                x0, y, x1, _ = item[1]
            else:
                continue
            if x1 - x0 < 65:
                continue
            group = next((ys for a, b, ys in groups if abs(a - x0) <= 2 and abs(b - x1) <= 2), None)
            if group is None:
                groups.append((x0, x1, [y]))
            else:
                group.append(y)
    frames = []
    for x0, x1, ys in groups:
        segment: list[float] = []
        for y in sorted({round(y, 2) for y in ys} | {float("inf")}):
            if segment and y - segment[-1] > 94:
                if len(segment) >= 3 and segment[-1] - segment[0] >= 14:
                    frames.append(pymupdf.Rect(x0, segment[0], x1, segment[-1]))
                segment = []
            segment.append(y)
    return frames


def _table_region(page: pymupdf.Page, cap: Caption, other_captions: list[Caption], expected: str,
                  boxes: list[pymupdf.Rect]) -> pymupdf.Rect | None:
    def near(rect):
        where = _distance(rect, cap.box)
        if where and where[1] <= 42 and not any(rect.intersects(c.box) for c in other_captions):
            return where
        return None

    rules = [r for r in _rule_frames(page) if near(r)]
    words = _words(expected)
    for group in (boxes, rules):
        choices = []
        for rect in group:
            if not (where := near(rect)):
                continue
            # A detector can miss rows above/below a group of merged cells.
            if group is boxes and any(rect in (rule + (-2, -2, 2, 2)) and rule.height > rect.height + 5 for rule in rules):
                continue
            found = _words(page.get_textbox(rect + (-2, -2, 2, 2)))
            if not found:
                continue
            recall = _coverage(words, found) if words else 1
            if recall < 0.75:
                continue
            precision = _coverage(found, words) if words else 1
            if words.total() >= 20 and precision < 0.45:
                continue
            choices.append(((recall, precision, -where[1], where[0] == "below", rect.get_area()), rect))
        if choices:
            return max(choices, key=lambda item: item[0])[1]
    return None


def _crosses_words(box: pymupdf.Rect, words: list[pymupdf.Rect]) -> bool:
    return any(0.05 * w.get_area() < (box & w).get_area() < 0.95 * w.get_area()
               for w in words if box.intersects(w))


def visual_region(page: pymupdf.Page, cap: Caption, captions: list[Caption], expected: str = "",
                  table_boxes: list[pymupdf.Rect] | None = None) -> pymupdf.Rect | None:
    others = [c for c in captions if c.page == cap.page and c != cap]
    if cap.kind == "figure":
        region = _figure_region(page, cap, others)
    else:
        region = _table_region(page, cap, others, expected, detected_tables(page) if table_boxes is None else table_boxes)
    if region is None:
        return None
    bounds = _page_bounds(page)
    region = region & bounds
    if region.is_empty:
        return None
    padded = (region + (-2, -2, 2, 2)) & bounds
    words = [pymupdf.Rect(w[:4]) for w in page.get_text("words")]
    for box in (padded, region):
        if not any(box.intersects(c.box) for c in (cap, *others)) and not _crosses_words(box, words):
            return box
    return None


class TableIndex:
    """Reuse the companion PDF’s table detection for all HTML captions."""

    def __init__(self, doc: pymupdf.Document):
        self.doc = doc
        self._boxes: dict[int, list[pymupdf.Rect]] = {}

    def boxes(self, page: pymupdf.Page) -> list[pymupdf.Rect]:
        if page.number not in self._boxes:
            self._boxes[page.number] = detected_tables(page)
        return self._boxes[page.number]

    @cached_property
    def _by_text(self):
        return [(page.number, box, _words(page.get_textbox(box))) for page in self.doc for box in self.boxes(page)]

    def match(self, text: str) -> tuple[int, pymupdf.Rect] | None:
        wanted = _words(text)
        if wanted.total() < 5:
            return None
        matches = [(number, box) for number, box, available in self._by_text
                   if _coverage(wanted, available) >= 0.90 and _coverage(available, wanted) >= 0.75]
        return matches[0] if len(matches) == 1 else None


def save_visual(page: pymupdf.Page, box: pymupdf.Rect | None, assets: Path, serial: int, kind: str,
                number: str = "", context: str = "") -> str:
    rect = ((box * page.rotation_matrix) & page.rect) if box is not None else page.rect
    if rect.is_empty or rect.is_infinite:
        raise ValueError("Invalid visual crop bounds")
    dpi = min(210, max(1, int(3600 * 72 / max(rect.width, rect.height))))
    name = f"{kind}-{serial:03d}.png"
    page.get_pixmap(clip=rect, dpi=dpi, alpha=False, annots=False).save(assets / name)
    label = {"table": "原文表格", "figure": "原文图片", "page": "原文图表"}[kind]
    if number:
        label += f" {number}"
    if box is None:
        label += f"（PDF 第 {page.number + 1} 页）"
    md = f"![{label}](./assets/{name})"
    if context.strip():
        md += f"\n\n{TABLE_CONTEXT}{escape(context.strip(), quote=False)}\n-->"
    return md


def prepare_local_visuals(doc: pymupdf.Document, stack, assets: Path,
                          warnings: list[str], captions_by_page: list[list[Caption]]) -> tuple[pymupdf.Document, dict[int, dict[str, str]], dict[int, str]]:
    """Keep screenshots from the input. Mask only verified regions in a disposable text-extraction copy."""
    edited = None
    marks: dict[int, dict[str, str]] = {}
    full_pages: dict[int, str] = {}
    serial = 0
    for page in doc:
        captions = captions_by_page[page.number]
        tables = detected_tables(page)
        regions = []
        ambiguous = False
        for cap in captions:
            box = visual_region(page, cap, captions, table_boxes=tables)
            if box is None or any(box.intersects(old) for old, *_ in regions):
                ambiguous = True
                break
            regions.append((box, cap.kind, cap.number))
        if not ambiguous:
            for box in tables:
                if not any(box.intersects(old) for old, *_ in regions) and not any(box.intersects(c.box) for c in captions):
                    regions.append(((box + (-2, -2, 2, 2)) & _page_bounds(page), "table", ""))
            # Don't redact through nearby text if an ambiguous boundary crosses a word.
            if regions:
                words = [pymupdf.Rect(word[:4]) for word in page.get_text("words")]
                ambiguous = any(_crosses_words(box, words) for box, *_ in regions)
        if not regions and not ambiguous and not page.rotation:
            continue
        if edited is None:
            edited = stack.enter_context(pymupdf.open())
            edited.insert_pdf(doc)
        private_page = edited[page.number]
        if page.rotation:
            # The text engine lays out horizontal text in unrotated page coordinates.
            # Keep the source orientation for the screenshots, but not for this private copy.
            private_page.set_rotation(0)
        if not regions and not ambiguous:
            continue
        if ambiguous:
            serial += 1
            md = save_visual(page, None, assets, serial, "page")
            if captions:
                # Isolate the captions in the text copy; the screenshot has untouched pixels.
                for cap in captions:
                    private_page.add_redact_annot(cap.box, fill=False)
                private_page.apply_redactions(images=pymupdf.PDF_REDACT_IMAGE_NONE,
                                              graphics=pymupdf.PDF_REDACT_LINE_ART_NONE)
                md += "\n\n" + "\n\n".join(c.text for c in captions)
            full_pages[page.number] = md
            warnings.append(f"PDF 第 {page.number + 1} 页的图表边界无法可靠裁剪，保留原页截图。")
            continue
        page_marks = marks[page.number] = {}
        replacements = []
        text_on_page = page.get_text()
        for box, kind, number in regions:
            serial += 1
            marker = f"P2OBSVIS{serial:05d}"
            while marker in text_on_page:
                marker += "X"
            original = page.get_textbox(box) if kind == "table" else ""
            page_marks[marker] = save_visual(page, box, assets, serial, kind, number, original)
            private_page.add_redact_annot(box, fill=False)
            replacements.append((box, marker))
        private_page.apply_redactions(graphics=pymupdf.PDF_REDACT_LINE_ART_REMOVE_IF_COVERED)
        for box, marker in replacements:
            size = min(8, max(4, box.width / 9))
            private_page.insert_text((box.x0 + 1, box.y0 + size + 1), marker, fontsize=size)
    return (edited if edited is not None else doc), marks, full_pages
