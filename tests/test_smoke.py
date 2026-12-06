"""Offline end-to-end smoke test: Runner -> HttpClient(transport) -> extract -> Store -> export.

Run: python -m pytest tests -q
"""
import asyncio
import io
import json

import pytest

from content_crawler.config import Config, DomainConfig
from content_crawler.http import Response
from content_crawler.scheduler import Runner
from content_crawler.store import Store

HOST = 'demo.hust.edu.vn'
BASE = f'https://{HOST}'
VI = 'Thông báo về việc đăng ký học phần học kỳ 2025.2 cho sinh viên Đại học Bách khoa Hà Nội. '


def make_pdf():
    import pymupdf as fitz
    doc = fitz.open()
    page = doc.new_page()
    # Built-in Helvetica has no Vietnamese glyphs; ASCII text is enough to test the pipeline.
    page.insert_text((72, 72), 'Quy che dao tao dai hoc HUST 2025. ' * 3)
    page.insert_text((72, 100), 'Dieu 1. Pham vi dieu chinh va doi tuong ap dung.')
    doc.set_metadata({'title': 'Quy che dao tao'})
    return doc.tobytes()


def make_docx():
    import docx
    d = docx.Document()
    d.add_paragraph(VI * 2)
    t = d.add_table(rows=2, cols=2)
    t.cell(0, 0).text, t.cell(0, 1).text = 'Mã HP', 'Tên học phần'
    t.cell(1, 0).text, t.cell(1, 1).text = 'IT3020', 'Toán rời rạc'
    buf = io.BytesIO(); d.save(buf); return buf.getvalue()


def make_xlsx():
    import openpyxl
    wb = openpyxl.Workbook(); ws = wb.active; ws.title = 'Lịch thi'
    ws.append(['Mã HP', 'Tên học phần', 'Ngày thi'])
    for i in range(5):
        ws.append([f'IT30{i}0', f'Học phần số {i} của chương trình', '2025-12-20'])
    buf = io.BytesIO(); wb.save(buf); return buf.getvalue()


HTML = f'''<html><head><title>Tin tức | HUST</title></head><body>
<nav>Trang chủ Giới thiệu Tuyển sinh</nav>
<article><h1>Đăng ký học phần</h1><p>{VI}</p><p>{VI}</p>
<table><tr><td>Đợt 1</td><td>01/12</td></tr></table></article>
<footer>© HUST</footer></body></html>'''.encode()
FLOOD = '''<html><head><title>Hãy đợi...</title><style>.floodblocker{}</style></head>
<body><div class="floodblocker">Hãy đợi...</div></body></html>'''.encode()

DOCX = 'application/vnd.openxmlformats-officedocument.wordprocessingml.document'
PAGES = {
    '/robots.txt': (200, 'text/plain', b'User-agent: *\nAllow: /\n'),
    '/news/dang-ky-hoc-phan.html': (200, 'text/html; charset=utf-8', HTML),
    '/uploads/quy-che.pdf': (200, 'application/pdf', make_pdf()),
    '/uploads/bieu-mau.docx': (200, DOCX, make_docx()),
    '/uploads/lich-thi.xlsx': (200, 'application/octet-stream', make_xlsx()),  # generic mime -> by extension
    '/uploads/cu.doc': (200, 'application/msword', b'\xd0\xcf\x11\xe0legacy'),
    '/flood': (200, 'text/html', FLOOD),
}


async def transport(url, cfg):
    path = url[len(BASE):] or '/'
    status, ctype, body = PAGES.get(path, (404, 'text/html', b''))
    return Response(url, status, {'content-type': ctype}, body)


@pytest.fixture
def crawl(tmp_path):
    source, output = tmp_path / 'src', tmp_path / 'out'
    (source / 'domains').mkdir(parents=True)
    urls = [BASE + p for p in PAGES if p != '/robots.txt']
    (source / 'domains' / f'{HOST}.txt').write_text('\n'.join(urls) + '\n', encoding='utf-8')
    (source / 'DONE').touch()
    cfg = DomainConfig(delay=0.01, retry_interval=3600, retry_max=3600, cooldown=0.01)
    config = Config(domains={HOST: cfg}, poll_interval=0.05, status_interval=60)
    store = Store(output / 'content.sqlite3', config.domains)
    from content_crawler.http import HttpClient
    runner = Runner(store, config, source, output, client=HttpClient(store, config, transport=transport),
                    marker=source / 'DONE')
    asyncio.run(runner.run(max_runtime=5))
    yield store, output
    store.close()


def test_html_pdf_docx_xlsx(crawl):
    store, output = crawl
    rows = {r['url'][len(BASE):]: r for r in store.db.execute('SELECT * FROM urls')}

    html = rows['/news/dang-ky-hoc-phan.html']
    assert html['status'] == 'SUCCESS' and html['title'] == 'Đăng ký học phần'
    assert 'Trang chủ Giới thiệu' not in html['content'] and '© HUST' not in html['content']
    assert 'Đợt 1 | 01/12' in html['content']

    pdf = rows['/uploads/quy-che.pdf']
    assert pdf['status'] == 'SUCCESS' and pdf['method'] == 'document:pdf'
    assert 'Dieu 1. Pham vi' in pdf['content'] and pdf['title'] == 'Quy che dao tao'

    docx = rows['/uploads/bieu-mau.docx']
    assert docx['status'] == 'SUCCESS' and 'IT3020 | Toán rời rạc' in docx['content']

    xlsx = rows['/uploads/lich-thi.xlsx']
    assert xlsx['status'] == 'SUCCESS' and '# Lịch thi' in xlsx['content']

    assert rows['/uploads/cu.doc']['status'] == 'FAILED_PERMANENT'
    assert 'Legacy' in rows['/uploads/cu.doc']['error']

    flood = rows['/flood']
    assert flood['status'] == 'RETRY' and 'Anti-flood' in flood['error']

    records = [json.loads(l) for l in (output / f'{HOST}.jsonl').read_text(encoding='utf-8').splitlines()]
    types = {r['url'][len(BASE):]: r['doc_type'] for r in records}
    assert types == {'/news/dang-ky-hoc-phan.html': 'html', '/uploads/quy-che.pdf': 'pdf',
                     '/uploads/bieu-mau.docx': 'docx', '/uploads/lich-thi.xlsx': 'xlsx'}
    assert set(records[0]) >= {'url', 'domain', 'title', 'content', 'final_url', 'content_hash', 'char_count'}


def test_dead_host_is_dropped(tmp_path):
    """A host that never answers is given up entirely instead of retried URL by URL."""
    from content_crawler.http import FetchProblem, HttpClient
    host = 'dead.hust.edu.vn'
    source, output = tmp_path / 'src', tmp_path / 'out'
    (source / 'domains').mkdir(parents=True)
    (source / 'domains' / f'{host}.txt').write_text(
        ''.join(f'https://{host}/p{i}\n' for i in range(30)), encoding='utf-8')
    (source / 'DONE').touch()

    async def dead(url, cfg):
        raise FetchProblem('temporary', 'ClientConnectorDNSError: no such host')

    cfg = DomainConfig(delay=0.01, retry_interval=0.01, retry_max=0.02, cooldown=0.01, max_delay=0.02)
    config = Config(domains={host: cfg}, poll_interval=0.05, status_interval=60)
    store = Store(output / 'content.sqlite3', config.domains)
    runner = Runner(store, config, source, output, client=HttpClient(store, config, transport=dead),
                    marker=source / 'DONE')
    assert asyncio.run(runner.run(max_runtime=10)) == 'completed'
    counts = store.counts(host)
    assert counts['FAILED_PERMANENT'] == 30 and counts['SUCCESS'] == 0
    assert store.db.execute("select count(*) from urls where error like 'host unreachable%'").fetchone()[0] > 20
    store.close()
