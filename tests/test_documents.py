from pathlib import Path
import re

import pymupdf
import pytest

from paper2obs import PaperError
from paper2obs import extract
from paper2obs.work import load, plan_batches, prepare, reading_context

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
        return (HTML if url.endswith('00001v2') else b'png-test-bytes', url)

    monkeypatch.setattr(extract, 'fetch', fetch)
    w = prepare(('arxiv', '2401.00001v2'), tmp_path / 'work')
    assert seen == ['https://arxiv.org/html/2401.00001v2', 'https://arxiv.org/html/2401.00001v2/curve.png']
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
