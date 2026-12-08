from http.client import IncompleteRead
import json
from pathlib import Path
import re

import pymupdf
import pytest

from paper2obs import PaperError
from paper2obs import extract, visuals
from paper2obs.cli import main
from paper2obs.protocol import mask, submit
from paper2obs.render import render
from paper2obs.visuals import Caption, page_captions, visual_region
from paper2obs.work import MD, load, plan_batches, prepare, reading_context

HTML = b'''<!doctype html><html><body><nav>Navigation</nav><article class="ltx_document">
<h1 class="ltx_title_document">A Simple Experiment</h1>
<div class="ltx_abstract"><h6 class="ltx_title_abstract">Abstract</h6>
<p>We explain the results of an experiment using a quadratic loss and distinguish each parameter.</p></div>
<section id="S1"><h2>1 Method</h2><p>We minimize <math alttext="L(x)"><mi>L</mi></math>.</p>
<table class="ltx_equation"><tr><td><math alttext="L(x)=x^2" display="block"></math></td>
<td class="ltx_tag_equation">(2)</td></tr></table>
<ul><li><span class="ltx_tag_item">&#8226;</span><p>First estimate.</p></li><li>Second estimate.</li></ul>
<figure><img src="2401.00001v2/curve.png"/><figcaption>Figure 1: Estimated loss.</figcaption></figure>
<span class="ltx_listing ltx_lst_language_python"><span class="ltx_listingline"># This is code</span>
<span class="ltx_listingline">x = 2</span></span></section>
<section><h2>References</h2><p>Doe. An earlier work.</p></section>
</article></body></html>'''


def test_arxiv_input_ids():
    assert extract.arxiv_id('https://arxiv.org/pdf/2401.00001v2.pdf?q=1') == '2401.00001v2'
    assert extract.arxiv_id('arXiv:math.AG/9901001v2') == 'math.AG/9901001v2'
    assert extract.arxiv_id('https://example.com/abs/2401.00001') is None
    assert extract.arxiv_id('https://arxiv.org/other/2401.00001') is None


def test_arxiv_html_and_context(tmp_path, monkeypatch):
    seen = []

    def fetch(url, **_):
        seen.append(url)
        return (HTML if "/html/" in url else make_visual_pdf(), url)

    monkeypatch.setattr(extract, 'fetch', fetch)
    w = prepare(('arxiv', '2401.00001v2'), tmp_path / 'work')
    assert seen == ['https://arxiv.org/html/2401.00001v2', 'https://arxiv.org/pdf/2401.00001v2']
    assert (w.path / 'assets/figure-001.png').is_file()
    assert '## Abstract' in w.markdown and '$L(x)$' in w.markdown and '\\tag{2}' in w.markdown
    assert '```python\n# This is code\nx = 2\n```' in w.markdown
    assert any(b.kind == 'list_item' and b.text == 'First estimate.' for b in w.blocks)
    assert not any('earlier work' in b.text or 'This is code' in b.text for b in w.blocks)
    assert any(b.kind == 'caption' and b.text.startswith('Figure 1') for b in w.blocks)
    assert load(w.path).blocks == w.blocks

    small = plan_batches(w, set(), target_chars=25, read_chars=90000)
    wide = plan_batches(w, set(), target_chars=1000, read_chars=90000)
    assert len(small) > len(wide)
    assert all(reading_context(w, group, 90000)['markdown'] == w.markdown for group in small + wide)
    chapter_budget = len(w.markdown) - 15
    intro = next(b for b in w.blocks if b.text == '1 Method')
    para = w.blocks[w.blocks.index(intro) + 1]
    context = reading_context(w, [intro], chapter_budget)
    assert context == reading_context(w, [para], chapter_budget)
    assert context['scope'] == 'chapter'
    assert 'Second estimate.' in context['markdown']
    assert ''.join(w.lines[context['from_line']-1:context['to_line']]) == context['markdown']

    (w.path / 'source.md').write_text(w.markdown + 'unexpected edit', encoding='utf-8')
    with pytest.raises(PaperError, match='原文或格式已变更'):
        load(w.path)


def test_arxiv_uses_citation_title_when_heading_is_only_an_id(tmp_path, monkeypatch):
    html = b'''<meta name="citation_title" content="A Simple Experiment">
<article class="ltx_document"><h1>arXiv:2401.00001v2</h1>
<p>We explain the results of an experiment using a quadratic loss and distinguish each parameter in model validation.</p>
</article>'''
    monkeypatch.setattr(extract, 'fetch', lambda url, **_: (html, url))
    work = prepare(('arxiv', '2401.00001v2'), tmp_path / 'work')
    assert work.meta['title'] == 'A Simple Experiment'
    assert work.meta['title_block'] is None


def make_visual_pdf() -> bytes:
    with pymupdf.open() as doc:
        page = doc.new_page()
        page.insert_text((50, 50), 'A Simple Experiment', fontsize=18)
        page.insert_text((50, 76), 'Body above the figure belongs in the note.')
        pix = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, 40, 60), False)
        pix.clear_with(100)
        page.insert_image(pymupdf.Rect(140, 105, 210, 210), pixmap=pix)
        pix.clear_with(160)
        page.insert_image(pymupdf.Rect(345, 115, 415, 220), pixmap=pix)
        page.insert_text((140, 246), 'Figure 1: Estimated loss.')
        page.insert_text((50, 280), 'Body after the figure remains intact.')

        for number, caption, cells in (
            (1, 'Reported accuracy.', [('Metric', 'Value'), ('Accuracy', '95%'), ('Recall', '92%')]),
            (2, 'Evaluated systems.', [('Model', 'Results', 'Cost'), ('Transformer', '28.4', '10^18'), ('RNN', '21.5', 'Baseline')]),
        ):
            page = doc.new_page()
            page.insert_text((60, 63), f'Table {number}: {caption}')
            for y in (82, 114, 146, 178):
                page.draw_line((60, y), (505, y))
            if number == 1:
                for x in (60, 265, 505):
                    page.draw_line((x, 82), (x, 178))
            for row, values in enumerate(cells):
                for x, text in zip((75, 275, 420), values):
                    page.insert_text((x, 103 + row * 32), text)
            page.insert_text((60, 216), 'A body paragraph following the table.')
        return doc.tobytes()


def test_arxiv_tables_are_original_pdf_crops_not_markup(tmp_path, monkeypatch):
    tables = b'''<table><caption>Table 1: Reported accuracy.</caption><tr><th>Metric</th><th>Value</th></tr>
<tr><td>Accuracy</td><td>95%</td></tr><tr><td>Recall</td><td>92%</td></tr></table>
<figure><table onmouseover="not_usable()"><caption>Table 2: Evaluated systems.</caption>
<tr><th>Model</th><th colspan="2">Results</th><th>Cost</th></tr>
<tr><td>Transformer</td><td>28.4</td><td><math><msup><mn>10</mn><mn>18</mn></msup></math></td></tr>
<tr><td>RNN</td><td>21.5</td><td>Baseline</td></tr></table></figure>
<p>A body paragraph following the table.</p>'''
    doc = HTML.replace(b'</section>\n<section><h2>References', tables + b'</section>\n<section><h2>References', 1)
    pdf = make_visual_pdf()
    seen = []

    def fetch(url, **_):
        seen.append(url)
        return (doc if '/html/' in url else pdf), url

    monkeypatch.setattr(extract, 'fetch', fetch)
    work = prepare(('arxiv', '2401.00001v2'), tmp_path / 'work')
    assert seen == ['https://arxiv.org/html/2401.00001v2', 'https://arxiv.org/pdf/2401.00001v2']
    assert '![原文图片 1](./assets/figure-001.png)' in work.markdown
    assert '![原文表格 1](./assets/table-002.png)' in work.markdown
    assert '![原文表格 2](./assets/table-003.png)' in work.markdown
    assert 'onmouseover' not in work.markdown and '<table' not in work.markdown
    assert not any(t.type == 'table_open' for t in MD.parse(work.markdown))
    assert 'Accuracy | 95%' in work.markdown and 'Transformer | 28.4' in work.markdown
    assert any(b.kind == 'caption' and b.text == 'Table 2: Evaluated systems.' for b in work.blocks)
    assert any(b.text == 'A body paragraph following the table.' for b in work.blocks)
    assert all('28.4' not in b.text for b in work.blocks)
    assert not work.meta['warnings']
    rows = [{'id': b.id, 'zh': '译文。' + ' '.join(mask(b)[1])} for b in work.blocks]
    submit(work, json.dumps(rows))
    note, assets = render(work, tmp_path / 'out', method='Transformer')
    output = note.read_text(encoding='utf-8')
    assert assets == note.parent / 'Transformer.assets'
    assert len(list(assets.glob('*.png'))) == 3
    assert '\n![原文表格 2](./Transformer.assets/table-003.png)\n' in output
    assert 'paper2obs:table-context' not in output and 'Transformer | 28.4' not in output
    # A single original-PDF crop spans both separated raster panels.
    group = pymupdf.Pixmap(assets / 'figure-001.png')
    assert 790 < group.width < 840 and 320 < group.height < 375
    with pymupdf.open(stream=pdf, filetype='pdf') as original:
        page = original[0]
        captions = page_captions(page)
        box = visual_region(page, captions[0], captions)
        pix = page.get_pixmap(clip=box, dpi=210, alpha=False, annots=False)
        assert (assets / 'figure-001.png').read_bytes() == pix.tobytes('png')
    for file in assets.glob('table-*.png'):
        shot = pymupdf.Pixmap(file)
        assert 1280 < shot.width < 1350 and 270 < shot.height < 310


def test_neighboring_figures_with_separate_captions_are_not_joined():
    with pymupdf.open(stream=make_visual_pdf(), filetype='pdf') as doc:
        page = doc[0]
        caption = page_captions(page)[0]
        other = Caption('figure', '2', 'Figure 2: Independent panel.', 0, pymupdf.Rect(345, 229, 450, 249))
        box = visual_region(page, caption, [caption, other])
        assert box is not None and box.x1 < 220


def test_known_page_fallback_and_unknown_caption(tmp_path, monkeypatch):
    raw = HTML.replace(b'Figure 1: Estimated loss.', b'Figure 8: A recognized caption.')
    raw = raw.replace(b'</article>', b'<figure><figcaption>Figure 9: No matching caption.</figcaption></figure></article>')
    with pymupdf.open() as doc:
        page = doc.new_page(width=410, height=610)
        page.insert_text((60, 80), 'Figure 8: A recognized caption.')
        pdf = doc.tobytes()
    monkeypatch.setattr(extract, 'fetch', lambda url, **_: (pdf, url))
    result = extract.html_to_markdown(raw, 'https://arxiv.org/html/2401.00001v2', tmp_path)
    assert '![原文图片 8（PDF 第 1 页）](./assets/figure-001.png)' in result.markdown
    assert 'Figure 9: No matching caption.' in result.markdown
    assert result.markdown.count('［未能定位原文图表截图］') == 1
    assert len(list(tmp_path.glob('*.png'))) == 1
    assert any('原 PDF 第 1 页' in w for w in result.warnings)
    assert any('图 9 未能' in w for w in result.warnings)


def test_uncaptioned_inline_images_stay_linked(tmp_path, monkeypatch):
    raw = HTML.replace(b'<ul>', b'<p>An inline icon <img src="2401.00001v2/icon.png" alt="icon"/> stays in the sentence.</p>\n<ul>', 1)
    monkeypatch.setattr(extract, 'fetch', lambda url, **_: (make_visual_pdf(), url))
    result = extract.html_to_markdown(raw, 'https://arxiv.org/html/2401.00001v2', tmp_path)
    assert '![icon](https://arxiv.org/html/2401.00001v2/icon.png)' in result.markdown
    assert '［未能定位原文图表截图］' not in result.markdown
    assert not any('无编号' in warning for warning in result.warnings)


def test_unmatched_figure_keeps_the_html_image(tmp_path, monkeypatch):
    with pymupdf.open() as doc:
        page = doc.new_page()
        page.insert_text((60, 80), 'Figure 1: A different caption.')
        pdf = doc.tobytes()
    monkeypatch.setattr(extract, 'fetch', lambda url, **_: (pdf, url))
    result = extract.html_to_markdown(HTML, 'https://arxiv.org/html/2401.00001v2', tmp_path)
    assert '![图 1（HTML 原图）](https://arxiv.org/html/2401.00001v2/curve.png)' in result.markdown
    assert '［未能定位原文图表截图］' not in result.markdown
    assert any('已保留 arXiv HTML 原图链接' in warning for warning in result.warnings)
    assert not list(tmp_path.glob('*.png'))


def test_unavailable_companion_pdf_keeps_html_images_and_table_text(tmp_path, monkeypatch):
    def fetch(url, **_):
        raise PaperError('network is unavailable')

    monkeypatch.setattr(extract, 'fetch', fetch)
    result = extract.html_to_markdown(HTML, 'https://arxiv.org/html/2401.00001v2', tmp_path)
    assert '![图 1（HTML 原图）](https://arxiv.org/html/2401.00001v2/curve.png)' in result.markdown
    assert any('无法读取配套原文 PDF' in warning for warning in result.warnings)


def test_local_pdf_screenshots_keep_caption_and_do_not_alter_input(tmp_path):
    input_pdf = tmp_path / 'visualized.pdf'
    original = make_visual_pdf()
    input_pdf.write_bytes(original)
    work = prepare(('pdf', str(input_pdf)), tmp_path / 'work')
    assert input_pdf.read_bytes() == original
    assert '![原文图片 1](./assets/figure-001.png)' in work.markdown
    assert '![原文表格 1](./assets/table-002.png)' in work.markdown
    assert '![原文表格 2](./assets/table-003.png)' in work.markdown
    assert 'P2OBSVIS' not in work.markdown
    assert not any(t.type == 'table_open' for t in MD.parse(work.markdown))
    assert any(b.text == 'Body after the figure remains intact.' for b in work.blocks)
    assert any(b.kind == 'caption' and b.text.startswith('Table 2:') for b in work.blocks)


@pytest.mark.parametrize("rotation", [90, 180, 270])
def test_rotated_pdf_screenshot_keeps_original_figure_pixels(tmp_path, rotation):
    path = tmp_path / "rotated.pdf"
    with pymupdf.open() as doc:
        page = doc.new_page(width=500, height=650)
        page.insert_text((60, 75), "This page contains the original figure.")
        page.draw_rect(pymupdf.Rect(100, 130, 230, 230), fill=(0, 0, 1), color=(0, 0, 1))
        page.insert_text((100, 251), "Figure 1: A blue rectangle.")
        page.set_rotation(rotation)
        doc.save(path)
    work = prepare(("pdf", str(path)), tmp_path / "work")
    shot = pymupdf.Pixmap(work.path / "assets/figure-001.png")
    assert shot.pixel(shot.width // 2, shot.height // 2) == (0, 0, 255)
    assert "./assets/figure-001.png" in work.markdown


def test_rotated_table_detection_is_in_the_same_coordinates_as_the_caption():
    with pymupdf.open(stream=make_visual_pdf(), filetype="pdf") as doc:
        page = doc[1]
        expected = visuals.detected_tables(page)
        assert expected
        page.set_rotation(90)
        assert visuals.detected_tables(page) == expected
        captions = page_captions(page)
        assert visual_region(page, captions[0], captions) is not None


def test_companion_table_index_scans_each_page_once(monkeypatch):
    calls = []
    detect = visuals.detected_tables

    def count(page):
        calls.append(page.number)
        return detect(page)

    monkeypatch.setattr(visuals, "detected_tables", count)
    with pymupdf.open(stream=make_visual_pdf(), filetype="pdf") as doc:
        index = visuals.TableIndex(doc)
        assert index.boxes(doc[1])
        assert index.match("Metric Value Accuracy 95 Recall 92")[0] == 1
        assert index.match("Unrelated numbers for a completely different example") is None
        assert sorted(calls) == [0, 1, 2]


@pytest.mark.parametrize("heading", [None, "Introduction"])
def test_pdf_does_not_drop_a_single_word_title_or_mistake_introduction_for_it(tmp_path, heading):
    path = tmp_path / "paper.pdf"
    with pymupdf.open() as doc:
        page = doc.new_page()
        if heading:
            page.insert_text((60, 55), heading, fontsize=20, fontname="hebo")
        page.insert_text((60, 100), "This paper reports a practical experiment.")
        doc.set_metadata({"title": "Graphormer"})
        doc.save(path)
    work = prepare(("pdf", str(path)), tmp_path / "work")
    assert work.meta["title"] == "Graphormer"
    assert work.meta["title_block"] is None
    if heading:
        assert work.blocks[0].level == 2


def test_pdf_metadata_title_is_used_when_there_is_no_title_heading(tmp_path):
    pdf = tmp_path / '2401.00001.pdf'
    with pymupdf.open() as doc:
        page = doc.new_page()
        page.insert_text((60, 85), 'We report the result of a preliminary study.')
        doc.set_metadata({'title': 'A Metadata Title'})
        doc.save(pdf)
    work = prepare(('pdf', str(pdf)), tmp_path / 'work')
    assert work.meta['title'] == 'A Metadata Title' and work.meta['title_block'] is None
    submit(work, json.dumps([{'id': b.id, 'zh': '测试译文。'} for b in work.blocks]))
    note, _ = render(load(work.path), tmp_path / 'out', method='Method-X')
    assert note.name == 'Method-X：A Metadata Title.md'
    assert 'aliases: ["A Metadata Title"]' in note.read_text(encoding='utf-8')


def test_pdf_captioned_appendix_survives_reference_omission(tmp_path):
    path = tmp_path / 'appendix.pdf'
    with pymupdf.open() as doc:
        p = doc.new_page()
        p.insert_text((60, 50), 'Appendix Test', fontsize=22, fontname='hebo')
        p.insert_text((60, 90), 'The main paper provides a worked example.')
        p = doc.new_page()
        p.insert_text((60, 50), 'References', fontsize=16, fontname='hebo')
        p.insert_text((60, 90), 'An earlier entry belongs to the bibliography.')
        p = doc.new_page()
        p.insert_text((60, 50), 'Additional Visualizations', fontsize=13, fontname='hebo')
        p.insert_text((60, 100), 'Figure 7: An appendix plot.')
        p.insert_text((60, 150), 'The appendix text is still useful.')
        doc.save(path)
    work = prepare(('pdf', str(path)), tmp_path / 'work')
    assert 'paper2obs:end-references' in work.markdown
    assert work.markdown.count('Figure 7: An appendix plot.') == 1
    assert any(b.kind == 'caption' and b.text == 'Figure 7: An appendix plot.' for b in work.blocks)
    rows = [{'id': b.id, 'zh': '译文。' + ' '.join(mask(b)[1])} for b in work.blocks]
    submit(work, json.dumps(rows))
    note, _ = render(work, tmp_path / 'out')
    markdown = note.read_text(encoding='utf-8')
    assert 'An earlier entry belongs to the bibliography.' not in markdown
    assert 'paper2obs:end-references' not in markdown
    assert '原文图表（PDF 第 3 页）' in markdown
    assert 'Figure 7: An appendix plot.' in markdown
    assert 'The appendix text is still useful.' in markdown


def make_pdf(path: Path):
    with pymupdf.open() as doc:
        page = doc.new_page()
        page.insert_text((50, 50), 'A Short Paper', fontsize=23, fontname='hebo')
        page.insert_textbox(pymupdf.Rect(50, 85, 270, 220),
                            'First column illustrates an example.\nThe next statement stays on the left.\nThis paragraph has several words.', fontsize=10)
        page.insert_textbox(pymupdf.Rect(315, 85, 550, 220),
                            'Second column describes the experiment.\nThis text should follow the left column.\nAnother line stays on the right.', fontsize=10)
        other = doc.new_page()
        other.insert_text((65, 95), 'Second page has some text to translate.')
        doc.save(path)


def test_native_pdf_and_arxiv_fallback(tmp_path, monkeypatch):
    path = tmp_path / 'A Short Paper.pdf'
    make_pdf(path)
    w = prepare(extract.source_locator(str(path)), tmp_path / 'local')
    assert w.meta['source']['extraction'] == 'pdf'
    assert w.markdown.index('First column') < w.markdown.index('Second column')
    assert any(b.page == 2 and 'Second page' in b.text for b in w.blocks)

    def fetch(url, **_):
        if '/html/' in url:
            return b'<html><body>HTML not available</body></html>', url
        assert url == 'https://arxiv.org/pdf/2401.00001v2'
        return path.read_bytes(), url

    monkeypatch.setattr(extract, 'fetch', fetch)
    w = prepare(('arxiv', '2401.00001v2'), tmp_path / 'fallback')
    assert w.meta['source']['extraction'] == 'arxiv-pdf'
    assert (w.path / 'original.pdf').is_file()
    assert any('已回退到 PDF' in note for note in w.meta['warnings'])


def test_truncated_arxiv_html_still_falls_back_to_pdf(tmp_path, monkeypatch):
    seen = []

    class FixtureResponse:
        def open(self, request, **_):
            self.url = request.full_url
            seen.append(self.url)
            return self

        def __enter__(self):
            return self

        def __exit__(self, *_):
            pass

        def read(self, _):
            if "/html/" in self.url:
                raise IncompleteRead(b"partial HTML")
            return make_visual_pdf()

        def geturl(self):
            return self.url

    monkeypatch.setattr(extract, "build_opener", lambda *_: FixtureResponse())
    work = prepare(("arxiv", "2401.00001v2"), tmp_path / "work")
    assert seen == ["https://arxiv.org/html/2401.00001v2", "https://arxiv.org/pdf/2401.00001v2"]
    assert work.meta["source"]["extraction"] == "arxiv-pdf"
    assert any("已回退" in warning for warning in work.meta["warnings"])


def test_arxiv_note_uses_the_resolved_version_for_identity(tmp_path, monkeypatch):
    seen = []

    def fetch(url, **_):
        seen.append(url)
        return (HTML if "/html/" in url else make_visual_pdf(), url)

    monkeypatch.setattr(extract, "fetch", fetch)
    work = prepare(("arxiv", "2401.00001"), tmp_path / "work")
    assert seen == ["https://arxiv.org/html/2401.00001", "https://arxiv.org/pdf/2401.00001v2"]
    assert work.meta["source"]["locator"] == "2401.00001"
    assert work.meta["source"]["resolved_locator"] == "2401.00001v2"
    submit(work, json.dumps([{"id": b.id, "zh": "译文。" + " ".join(mask(b)[1])} for b in work.blocks]))
    note, _ = render(work, tmp_path / "out")
    assert 'source: "https://arxiv.org/abs/2401.00001v2"' in note.read_text()
    assert 'source_id: "arxiv:2401.00001v2"' in note.read_text()


def test_local_pdf_identity_and_resume_check(tmp_path, capsys):
    pdf = tmp_path / "paper.pdf"
    make_pdf(pdf)
    work = prepare(("pdf", str(pdf)), tmp_path / "work")
    digest = extract.file_sha256(pdf)
    assert work.meta["source"]["sha256"] == digest
    submit(work, json.dumps([{"id": b.id, "zh": "译文。"} for b in work.blocks]))
    note, _ = render(work, tmp_path / "out")
    assert f'source_id: "pdf:sha256:{digest}"' in note.read_text()
    # Alter the original at the same path without touching the workspace.
    with pymupdf.open(pdf) as doc:
        doc[0].insert_text((50, 300), "The paper was revised.")
        doc.saveIncr()
    assert main(["translate", str(pdf), "--work", str(work.path), "--out", str(tmp_path / "out")]) == 1
    assert "原 PDF 内容已改变" in capsys.readouterr().err


def test_scanned_pdf_fails_without_a_partial_workspace(tmp_path):
    path = tmp_path / 'scan.pdf'
    with pymupdf.open() as doc:
        page = doc.new_page()
        page.draw_rect(pymupdf.Rect(20, 20, 300, 250), fill=(0.5, 0.5, 0.5))
        doc.save(path)
    with pytest.raises(PaperError, match='OCR'):
        prepare(('pdf', str(path)), tmp_path / 'scan')
    assert not (tmp_path / 'scan').exists()
    assert not list(tmp_path.glob('.paper2obs-*'))


def test_pdf_heading_heuristics():
    markdown = '**Abstract**\n\n**2.1** **Results**\n\n```\n**References**\n```\n**Bibliography**'
    text = extract._pdf_headings(markdown, False)
    assert re.search(r'^### 2\.1 Results$', text, re.M)
    assert '## Abstract' in text and '## Bibliography' in text
    assert '```\n**References**\n```' in text
