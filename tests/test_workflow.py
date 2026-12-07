from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from threading import Thread

import pytest

from paper2obs import PaperError
from paper2obs.cli import main
from paper2obs.extract import Extraction
from paper2obs.protocol import batch_payload, mask, status, submit
from paper2obs.render import render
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
    assert note.name == '2401.00001.md'
    assert assets and (assets / 'curve.svg').is_file()
    markdown = note.read_text()
    assert '## 1 Method · 方法' in markdown
    assert 'We use $L(x)$ [1] and measure a 3.5% change.\n\n我们采用 $L(x)$ [1]，测得 3.5% 的变化。' in markdown
    assert '- First item.\n\n  第一项。\n\n- Second item.' in markdown
    assert sum(t.type == 'list_item_open' for t in MD.parse(markdown)) == 2
    assert markdown.count('L(x)=x^2') == 1 and markdown.endswith('Author. Previous work.\n')
    assert '![](./assets/' not in markdown and '(./2401.00001.assets/curve.svg)' in markdown
    with pytest.raises(PaperError, match='不会覆盖'):
        render(work, out)
    assert note.read_text() == markdown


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
                     '--model', 'test-double', '--target-chars', '60', '--json']) == 0
        final = json.loads(capsys.readouterr().out)
        assert final['note'] == str(out / '2401.00001.md')
        assert status(load(work.path)).ok
    finally:
        http.shutdown()
        http.server_close()
        thread.join(timeout=3)
    assert requests[0][2] == requests[1][2] and '重复 ID' in requests[1][4]
    assert all(path == '/v1/chat/completions' and model == 'test-double' and first not in ids and source == work.markdown
               for path, model, ids, source, _ in requests)
