from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.metadata import version
import errno
import json
import os
import stat
from threading import Thread
from urllib.parse import unquote

import pytest

from paper2obs import PaperError
from paper2obs.cli import main
from paper2obs.extract import Extraction
from paper2obs.protocol import batch_payload, mask, status, submit
from paper2obs.render import preflight, render
from paper2obs.work import MD, load, prepare

PAPER = '''# A Short Paper

## 1 Method

We use $L(x)$ [1] and measure a 3.5% change.

- First item.
- Second item.

$$
L(x)=x^2
$$

![Loss curve](./assets/curve.svg)

Figure 1: Loss curve.

## References

Author. Previous work.
'''


def fake_extract(_source, stage):
    assets = stage / 'assets'
    assets.mkdir()
    (assets / 'curve.svg').write_text('<svg xmlns="http://www.w3.org/2000/svg" width="32" height="32"></svg>')
    return Extraction(PAPER, 'arxiv-html')


@pytest.fixture
def work(tmp_path, monkeypatch):
    monkeypatch.setattr('paper2obs.work.extract_input', fake_extract)
    return prepare(('arxiv', '2401.00001'), tmp_path / 'work')


def chinese_fixture(work):
    texts = ['一篇短论文', '方法', '我们采用 ⟦K1⟧ ⟦K2⟧，测得 ⟦K3⟧ 的变化。',
             '第一项。', '第二项。', '图 ⟦K1⟧：损失曲线。', '参考文献']
    return [{'id': b.id, 'zh': zh} for b, zh in zip(work.blocks, texts, strict=True)]


def test_packet_keeps_the_whole_original(work):
    paragraph = work.blocks[2]
    packet = batch_payload(work, [paragraph], 90000)
    assert packet['read_context']['markdown'] == work.markdown
    assert packet['global_context']['title'] == 'A Short Paper'
    assert [r['id'] for r in packet['targets']] == [paragraph.id]
    assert packet['targets'][0]['protected'] == {'⟦K1⟧': '$L(x)$', '⟦K2⟧': '[1]', '⟦K3⟧': '3.5%'}
    assert mask(work.blocks[1]) == ('Method', {})


def test_invalid_batch_not_committed(work):
    rows = chinese_fixture(work)
    submit(work, json.dumps(rows[:1]), {rows[0]['id']})
    original = (work.path / 'translations.jsonl').read_bytes()
    for data, expected in [
        ([{'id': rows[2]['id'], 'zh': '缺了公式。'}], '占位符'),
        ([rows[0], rows[0]], '重复 ID'),
        ([{'id': rows[1]['id'], 'zh': '方法 2。'}], '未受保护的数字'),
        ([{'id': 'unrecognized', 'zh': '错了。'}], '不属于'),
    ]:
        with pytest.raises(PaperError, match=expected):
            submit(work, json.dumps(data))
    with pytest.raises(PaperError, match='批次缺少 ID'):
        submit(work, json.dumps(rows[:1]), {r['id'] for r in rows[:2]})
    assert (work.path / 'translations.jsonl').read_bytes() == original
    assert len(status(work).missing) == 6


def test_render_bilingual_note_and_do_not_overwrite(work, tmp_path):
    out = tmp_path / 'Obsidian Vault' / 'Papers'
    with pytest.raises(PaperError, match='质检未通过'):
        render(work, out)
    assert not out.exists()
    rows = chinese_fixture(work)
    assert submit(work, '\n'.join(json.dumps(row) for row in rows)) == len(rows)
    note, assets = render(work, out)
    assert note.name == '一篇短论文.md'
    assert assets == out / '一篇短论文.assets' and (assets / 'curve.svg').is_file()
    markdown = note.read_text()
    assert 'cssclasses: ["paper2obs-columns"]' in markdown
    assert ('## <span class="paper2obs-heading"><span lang="en">1 Method</span> '
            '<span lang="zh-CN">1 方法</span></span>\n') in markdown
    assert '- > [!paper2obs-pair] 中英对照\n' in markdown
    assert '  > > First item.\n' in markdown and '  > > 第一项。\n' in markdown
    assert sum(t.type == 'list_item_open' for t in MD.parse(markdown)) == 2
    assert markdown.count('L(x)=x^2') == 1
    assert '>References</span>' not in markdown and 'Author. Previous work.' not in markdown
    assert '(./assets/' not in markdown
    with pytest.raises(PaperError, match='不会覆盖'):
        render(work, out)
    assert note.read_text() == markdown


def test_legacy_visual_workspace_requires_reimport_without_losing_translations(work, tmp_path):
    rows = chinese_fixture(work)
    submit(work, json.dumps(rows))
    del work.meta['visuals']
    out = tmp_path / 'legacy-out'
    with pytest.raises(PaperError, match='重新 prepare'):
        render(work, out)
    assert not out.exists() and status(work).ok


def test_columns_render_keeps_headings_and_attachments_full_width(work, tmp_path, capsys):
    rows = chinese_fixture(work)
    submit(work, json.dumps(rows))
    out = tmp_path / 'columns'
    assert main(['render', str(work.path), '--out', str(out), '--method', 'Method-X', '--json']) == 0
    result = json.loads(capsys.readouterr().out)
    note, assets = out / 'Method-X：一篇短论文.md', out / 'Method-X.assets'
    assert result['note'] == str(note) and result['assets'] == str(assets)
    assert (assets / 'curve.svg').is_file()
    _, frontmatter, body = note.read_text(encoding='utf-8').split('---\n', 2)
    assert 'cssclasses: ["paper2obs-columns"]' in frontmatter
    assert body.count('[!paper2obs-pair]') == 3 and body.count('[!paper2obs-pair-caption]') == 1
    assert '> > We use $L(x)$ [1] and measure a 3.5% change.\n' in body
    assert '> > 我们采用 $L(x)$ [1]，测得 3.5% 的变化。\n' in body
    assert '\n![Loss curve](./Method-X.assets/curve.svg)\n' in body
    assert '\n$$\nL(x)=x^2\n$$\n' in body and body.count('L(x)=x^2') == 1
    assert '>References</span>' not in body and 'Author. Previous work.' not in body
    assert [t.tag for t in MD.parse(body) if t.type == 'heading_open'] == ['h1', 'h2']
    assert body.count('class="paper2obs-heading"') == 2


@pytest.mark.parametrize(('name', 'method', 'stem', 'asset_stem'), [
    ('自定义题名.md', '方法 X (v2) 100%', '自定义题名', '方法 X (v2) 100%'),
    ('重新理解注意力:一项实证研究', None, '重新理解注意力：一项实证研究', '重新理解注意力：一项实证研究'),
    (None, None, '一篇短论文：副题', '一篇短论文：副题'),
])
def test_attachment_names_resolve_in_markdown(work, tmp_path, name, method, stem, asset_stem):
    rows = chinese_fixture(work)
    rows[0]['zh'] = '一篇短论文：副题'
    submit(work, json.dumps(rows))
    out = tmp_path / 'out'
    note, assets = render(work, out, name=name, method=method)
    assert note == out / f'{stem}.md' and assets == out / f'{asset_stem}.assets'
    images = [token.attrGet('src') for block in MD.parse(note.read_text(encoding='utf-8'))
              for token in (block.children or []) if token.type == 'image']
    assert [note.parent / unquote(src) for src in images] == [assets / 'curve.svg']
    assert '%E' not in note.read_text(encoding='utf-8')  # non-ASCII names stay readable in the note
    assert (assets / 'curve.svg').read_bytes() == (work.path / 'assets' / 'curve.svg').read_bytes()


def test_preflight_reports_a_predicted_note_without_blocking(work, tmp_path):
    out = tmp_path / 'out'
    out.mkdir()
    predicted = out / 'Method-X：A Short Paper.md'
    predicted.write_text('an older note', encoding='utf-8')
    assert preflight(work, out, method='Method-X') == [predicted]
    assert preflight(work, out, name='Another Name') == []


def test_preflight_requires_a_name_when_no_title_is_known(tmp_path, monkeypatch):
    monkeypatch.setattr('paper2obs.work.extract_input', lambda *_: Extraction('## Method\n', 'pdf'))
    work = prepare(('pdf', str(tmp_path / 'download-8c017cf4.pdf')), tmp_path / 'work')
    with pytest.raises(PaperError, match='--name'):
        preflight(work, tmp_path / 'out')


def test_published_note_is_readable_and_survives_missing_hard_links(work, tmp_path, monkeypatch):
    submit(work, json.dumps(chinese_fixture(work)))
    note, assets = render(work, tmp_path / 'out')
    assert stat.S_IMODE(os.stat(note).st_mode) == 0o644
    assert stat.S_IMODE(os.stat(assets).st_mode) == 0o755

    def no_hard_links(*_):
        raise OSError(errno.ENOTSUP, 'hard links are not supported here')

    monkeypatch.setattr('paper2obs.render.os.link', no_hard_links)
    other = tmp_path / 'fallback'
    fallback_note, _ = render(work, other)
    assert fallback_note.read_text(encoding='utf-8') == note.read_text(encoding='utf-8')
    with pytest.raises(PaperError, match='不会覆盖'):
        render(work, other)
    assert fallback_note.read_text(encoding='utf-8') == note.read_text(encoding='utf-8')


@pytest.mark.parametrize('option', ['name', 'method'])
@pytest.mark.parametrize('value', ['../other', 'subdir/note', r'subdir\note', '..', ''])
def test_publish_names_cannot_set_the_output_directory(work, tmp_path, option, value):
    submit(work, json.dumps(chinese_fixture(work)))
    target = tmp_path / 'out'
    with pytest.raises(PaperError, match=f'--{option}'):
        render(work, target, **{option: value})
    assert not target.exists() and not (tmp_path / 'other.md').exists()


@pytest.mark.parametrize(('kind', 'locator', 'heading'), [
    ('arxiv', '2401.00001', ''),
    ('arxiv', '2401.00001v2', '# arXiv：2401.00001v2\n\n'),
    ('arxiv', 'math.AG/9901001', '# math.AG/9901001\n\n'),
    ('pdf', 'download-8c017cf4.pdf', ''),
])
def test_missing_title_never_uses_source_as_a_title(tmp_path, monkeypatch, kind, locator, heading):
    source = heading + '## Method\n'
    monkeypatch.setattr('paper2obs.work.extract_input', lambda *_: Extraction(source, kind))
    work = prepare((kind, locator), tmp_path / 'work')
    rows = [{'id': b.id, 'zh': mask(b)[0] if b.level == 1 else '方法'} for b in work.blocks]
    submit(work, json.dumps(rows))
    assert work.meta['title'] is None and work.meta['title_block'] is None
    assert 'title' not in batch_payload(work, work.blocks, 90000)['global_context']
    out = tmp_path / 'out'
    with pytest.raises(PaperError, match='--name'):
        render(work, out, method='Method-X')
    assert not out.exists()
    note, _ = render(work, out, name='Method-X：一篇短论文', method='Method-X')
    assert note.name == 'Method-X：一篇短论文.md'
    frontmatter = note.read_text(encoding='utf-8').split('---\n', 2)[1]
    props = {row.partition(': ')[0]: row.partition(': ')[2] for row in frontmatter.splitlines()}
    assert not {'title', 'title_zh', 'aliases'}.intersection(props)
    assert locator in props['source']


@pytest.mark.parametrize('metadata_title', ['Microsoft Word - Draft.docx', 'untitled', 'LaTeX', 'paper.dvi',
                                           'https://example.com/paper', 'Draft'])
def test_metadata_titles_that_are_not_paper_titles_are_ignored(tmp_path, monkeypatch, metadata_title):
    source = '## Method\n\nA paragraph with several English words to translate.'
    monkeypatch.setattr('paper2obs.work.extract_input', lambda *_: Extraction(source, 'pdf', title=metadata_title))
    work = prepare(('pdf', str(tmp_path / 'local-paper.pdf')), tmp_path / 'work')
    assert work.meta['title'] is None
    assert any('--name' in warning for warning in work.meta['warnings'])


def test_legacy_manifest_rechecks_title_without_rewriting_work(tmp_path, monkeypatch):
    monkeypatch.setattr('paper2obs.work.extract_input', lambda *_: Extraction('## Method\n', 'pdf'))
    work = prepare(('pdf', str(tmp_path / 'download-8c017cf4.pdf')), tmp_path / 'work')
    submit(work, json.dumps({'id': work.blocks[0].id, 'zh': '方法'}))
    old_meta = {key: value for key, value in work.meta.items() if key != 'title_block'}
    old_meta['title'] = 'download-8c017cf4'
    manifest = work.path / 'manifest.json'
    old_bytes = json.dumps(old_meta).encode()
    manifest.write_bytes(old_bytes)
    reopened = load(work.path)
    assert reopened.meta['title'] is None and reopened.blocks == work.blocks and status(reopened).ok
    with pytest.raises(PaperError, match='--name'):
        render(reopened, tmp_path / 'out')
    assert manifest.read_bytes() == old_bytes


@pytest.mark.parametrize('target_name', ['Method-X：一篇短论文.md', 'Method-X.assets'])
def test_explicit_name_conflict_is_checked_before_translation(work, tmp_path, monkeypatch, capsys, target_name):
    out = tmp_path / 'out'
    out.mkdir()
    target = existing = out / target_name
    if target.suffix == '.assets':
        target.mkdir()
        existing = target / 'curve.svg'
    existing.write_text('Keep existing output.', encoding='utf-8')
    monkeypatch.setattr('paper2obs.cli.complete', lambda *_: pytest.fail('must not call API'))
    naming = ['--method', 'Method-X'] if target.suffix == '.assets' else ['--name', target.stem]
    assert main(['translate', '2401.00001', '--work', str(work.path), '--out', str(out), *naming]) == 1
    error = capsys.readouterr().err
    assert '不会覆盖' in error and target_name in error
    assert list(out.iterdir()) == [target]
    assert existing.read_text(encoding='utf-8') == 'Keep existing output.'


def test_reading_output_omits_only_named_backmatter(tmp_path, monkeypatch):
    source = '''# A Short Paper

## Results

We follow [prior work](https://arxiv.org/html/2401.00001#bib1) [1].

![Result figure](./assets/body.svg)

```markdown
## References
```

##### **Acknowledgments:**

A brief thank-you to our colleagues.

## 6. References

A bibliography entry.

![Bibliography attachment](./assets/references.svg)

### Extra citations

A nested bibliography entry.

### Appendix A: Additional results

This appendix follows the bibliography.
'''

    def extract_fixture(_, stage):
        assets = stage / 'assets'
        assets.mkdir()
        for name in ('body.svg', 'references.svg'):
            (assets / name).write_text('<svg xmlns="http://www.w3.org/2000/svg"/>', encoding='utf-8')
        return Extraction(source, 'arxiv-html')

    monkeypatch.setattr('paper2obs.work.extract_input', extract_fixture)
    work = prepare(('arxiv', '2401.00001'), tmp_path / 'work')
    rows = [{'id': b.id, 'zh': '译文。' + ' '.join(mask(b)[1])} for b in work.blocks]
    submit(work, json.dumps(rows))
    note, attachments = render(work, tmp_path / 'reading')
    result = note.read_text(encoding='utf-8')
    assert '[prior work](https://arxiv.org/html/2401.00001#bib1) [1]' in result
    assert 'A brief thank-you' not in result and 'bibliography entry.' not in result
    assert '>**Acknowledgments:**</span>' not in result and '>6. References</span>' not in result
    assert '```markdown\n## References\n```' in result
    assert '### Appendix A: Additional results' in result and 'This appendix follows' in result
    assert {p.name for p in attachments.iterdir()} == {'body.svg'}

    full = tmp_path / 'full'
    assert main(['render', str(work.path), '--out', str(full), '--include-backmatter']) == 0
    full_text = (full / note.name).read_text(encoding='utf-8')
    assert 'A brief thank-you' in full_text and 'A nested bibliography entry.' in full_text
    assert (full / attachments.name / 'references.svg').is_file()
    assert (work.path / 'source.md').read_text(encoding='utf-8') == source and status(work).ok


def test_columns_keep_two_sibling_cells_inside_each_nested_list_item(tmp_path, monkeypatch):
    source = '''1. Top-level item.
   - Nested item runs over
     two lines.

     A continuation paragraph under the same list item.
2. Next item.

![原文表格](./assets/table-001.png)
'''

    def fixture(_, stage):
        (stage / 'assets').mkdir()
        (stage / 'assets' / 'table-001.png').write_bytes(b'fixture-image')
        return Extraction(source, 'pdf')

    monkeypatch.setattr('paper2obs.work.extract_input', fixture)
    work = prepare(('pdf', str(tmp_path / 'lists.pdf')), tmp_path / 'work')
    submit(work, json.dumps([{'id': b.id, 'zh': '译文。'} for b in work.blocks]))
    note, _ = render(work, tmp_path / 'out', name='lists')
    body = note.read_text(encoding='utf-8').split('---\n', 2)[2]
    assert '   - > [!paper2obs-pair] 中英对照\n' in body
    assert '     > > Nested item runs over\n     > > two lines.\n' in body
    tokens = MD.parse(body)
    assert [t.level for t in tokens if t.type == 'list_item_open'] == [1, 3, 1]
    assert [t.level for t in tokens if t.type == 'blockquote_open'] == [2, 3, 3, 4, 5, 5, 4, 5, 5, 2, 3, 3]
    assert not any(t.type == 'table_open' for t in tokens)
    assert body.endswith('\n![原文表格](./lists.assets/table-001.png)\n')


def test_column_heading_is_one_heading_and_keeps_inline_formatting(tmp_path, monkeypatch):
    source = '# A *small* study of $L$\n\n### 3.2. Analysis of `model` in 2 variants\n'
    monkeypatch.setattr('paper2obs.work.extract_input', lambda *_: Extraction(source, 'pdf'))
    work = prepare(('pdf', str(tmp_path / 'paper.pdf')), tmp_path / 'work')
    zh = ['研究 ⟦K1⟧', '用 ⟦K2⟧ 种方案分析 ⟦K1⟧']
    submit(work, json.dumps([{'id': b.id, 'zh': text} for b, text in zip(work.blocks, zh, strict=True)]))
    note, _ = render(work, tmp_path / 'out')
    body = note.read_text(encoding='utf-8').split('---\n', 2)[2]
    tokens = MD.parse(body)
    assert [t.tag for t in tokens if t.type == 'heading_open'] == ['h1', 'h3']
    title, section = [t.children for t in tokens if t.type == 'inline']
    assert sum(t.type == 'em_open' for t in title) == 1
    assert [t.content for t in title if t.type == 'math_inline'] == ['L', 'L']
    assert [t.content for t in section if t.type == 'code_inline'] == ['model', 'model']
    assert '<span lang="zh-CN">研究 $L$</span>' in body
    assert '<span lang="en">3.2. Analysis of `model` in 2 variants</span>' in body
    assert '<span lang="zh-CN">3.2. 用 2 种方案分析 `model`</span>' in body
    assert body.count('<span lang="en">') == body.count('<span lang="zh-CN">') == 2


def test_cli_reports_package_version(capsys):
    with pytest.raises(SystemExit) as exc:
        main(["--version"])
    assert exc.value.code == 0
    assert capsys.readouterr().out == f"paper2obs {version('paper2obs')}\n"


def test_css_can_be_exported_without_a_vault(capsys):
    assert main(['css']) == 0
    css = capsys.readouterr().out
    assert '.markdown-preview-view.paper2obs-columns' in css
    assert 'grid-template-columns: repeat(2, minmax(0, 1fr));' in css


@pytest.mark.parametrize(('source', 'zh', 'title_zh', 'aliases'), [
    ('# Model 42: "Search"', '模型 ⟦K1⟧: "检索" [A*]',
     '模型 42: "检索" [A*]', ['Model 42: "Search"', '模型 42: "检索" [A*]']),
    ('# BERT', 'BERT', 'BERT', ['BERT']),
])
def test_render_title_properties(source, zh, title_zh, aliases, tmp_path, monkeypatch):
    monkeypatch.setattr('paper2obs.work.extract_input', lambda *_: Extraction(source, 'pdf'))
    work = prepare(('pdf', str(tmp_path / 'local-paper.pdf')), tmp_path / 'work')
    submit(work, json.dumps({'id': work.blocks[0].id, 'zh': zh}))
    note, _ = render(work, tmp_path / 'out')
    _, frontmatter, body = note.read_text(encoding='utf-8').split('---\n', 2)
    props = {key: json.loads(value) for key, _, value in (row.partition(': ') for row in frontmatter.splitlines())
             if key in {'note_type', 'aliases', 'title_zh'}}
    assert props['note_type'] == 'paper-translation'
    assert props['aliases'] == aliases
    assert props.get('title_zh') == title_zh
    if '[A*]' in zh:
        assert r'\[A\*\]' in body  # escape for Markdown, not for the alias or title property


def test_api_retries_transient_failures_and_stops_on_client_errors(monkeypatch, capsys):
    from paper2obs.api import ApiSettings, complete

    attempts = []
    statuses = [429, 503, 200]

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_POST(self):
            self.rfile.read(int(self.headers['Content-Length']))
            attempts.append(len(attempts) + 1)
            code = statuses[min(len(attempts), len(statuses)) - 1]
            if code == 200:
                body = json.dumps({'choices': [{'message': {'content': 'ok'}, 'finish_reason': 'stop'}]}).encode()
            else:
                body = b'{"error": "busy"}'
            self.send_response(code)
            self.send_header('Retry-After', '1')
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    http = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    thread = Thread(target=http.serve_forever, daemon=True)
    thread.start()
    monkeypatch.setattr('paper2obs.api.time.sleep', lambda *_: None)
    settings = ApiSettings(f'http://127.0.0.1:{http.server_port}/v1/chat/completions', 'test-double', '')
    try:
        assert complete(settings, {'targets': []}) == 'ok'
        assert len(attempts) == 3
        assert '重试' in capsys.readouterr().err
        statuses[:] = [400]
        with pytest.raises(PaperError, match='HTTP 400'):
            complete(settings, {'targets': []})
        assert len(attempts) == 4  # a client error is not retried
    finally:
        http.shutdown()
        http.server_close()
        thread.join(timeout=3)


def test_cli_bookkeeping(work, tmp_path, capsys):
    path = str(work.path)
    assert main(['batch', path, '--targets-only', '--target-chars', '5']) == 0
    packet = json.loads(capsys.readouterr().out)
    assert 'markdown' not in packet['read_context'] and packet['read_context']['scope'] == 'document'
    assert packet['read_context']['to_line'] > packet['targets'][0]['line']
    assert main(['check', path, '--json']) == 1
    assert len(json.loads(capsys.readouterr().out)['missing_ids']) == 7
    response = tmp_path / 'response.json'
    response.write_text(json.dumps({'translations': chinese_fixture(work)}))
    assert main(['submit', path, str(response), '--json']) == 0
    assert json.loads(capsys.readouterr().out) == {'submitted': 7}
    assert main(['batches', path, '--json']) == 0
    assert json.loads(capsys.readouterr().out)['batches'] == []


def test_api_cli_resume_retry_and_publish(work, tmp_path, monkeypatch, capsys):
    expected = {r['id']: r['zh'] for r in chinese_fixture(work)}
    first = work.blocks[0].id
    submit(work, json.dumps({'id': first, 'zh': expected[first]}))
    requests = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_POST(self):
            req = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
            prompt = req['messages'][0]['content']
            data = json.loads(req['messages'][1]['content'])
            ids = [t['id'] for t in data['targets']]
            requests.append((self.path, req['model'], ids, data['read_context']['markdown'], prompt))
            rows = [{'id': key, 'zh': expected[key]} for key in ids]
            if len(requests) == 1:
                rows.append(rows[0])  # deliberate structural failure, not written to disk
            message = json.dumps({'translations': rows}, ensure_ascii=False)
            body = json.dumps({'choices': [{'message': {'content': message}, 'finish_reason': 'stop'}]}).encode()
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    http = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    thread = Thread(target=http.serve_forever, daemon=True)
    thread.start()
    try:
        monkeypatch.setenv('PAPER2OBS_API_BASE', f'http://127.0.0.1:{http.server_port}/v1')
        monkeypatch.delenv('PAPER2OBS_API_KEY', raising=False)
        out = tmp_path / 'api-out'
        assert main(['translate', '2401.00001', '--work', str(work.path), '--out', str(out),
                     '--method', 'Method-X', '--model', 'test-double', '--target-chars', '60', '--json']) == 0
        final = json.loads(capsys.readouterr().out)
        note = out / 'Method-X：一篇短论文.md'
        assert final['note'] == str(note)
        assert final['assets'] == str(out / 'Method-X.assets')
        assert 'cssclasses: ["paper2obs-columns"]' in note.read_text(encoding='utf-8')
        assert status(load(work.path)).ok
    finally:
        http.shutdown()
        http.server_close()
        thread.join(timeout=3)
    assert requests[0][2] == requests[1][2] and '重复 ID' in requests[1][4]
    assert all(path == '/v1/chat/completions' and model == 'test-double' and first not in ids and source == work.markdown
               for path, model, ids, source, _ in requests)
