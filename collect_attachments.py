#!/usr/bin/env python3
"""Thu link file đính kèm (pdf/doc/xls/ppt) từ các trang đã crawl, để crawl tiếp nội dung file.

Nhiều bài (vd tin eHUST "Quy chế đào tạo", "Khung kế hoạch năm học") chỉ có tiêu đề + link file;
nội dung thật nằm trong file. Công cụ này tải lại các trang đó (chậm, tôn trọng --delay), lấy
link tài liệu trong HTML (kể cả trong JSON __NEXT_DATA__ của Next.js), chuẩn hóa URL
(dấu cách, tiếng Việt -> %XX) rồi ghi `<out>/domains/<host>.txt` + `<out>/DONE`.

Usage:
    python collect_attachments.py recrawl/out_ehust/e.hust.edu.vn.jsonl --max-chars 1000 \
        --extra-urls retry_urls.txt --allow-prefix https://storage.googleapis.com/hust-files/ \
        --out recrawl/attachments
"""
from __future__ import annotations

import argparse
import html as htmllib
import json
import logging
import re
import time
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import quote, unquote, urljoin, urlsplit, urlunsplit

UA = 'HustContentCrawler/1.0 (student IR project)'
# href values in HTML or in escaped JSON strings (href=\"...\"); file names may contain spaces.
HREF_RE = re.compile(r'''href=\\?["']([^"'<>]+?)\\?["']''', re.I)
DOC_EXT = re.compile(r'\.(pdf|docx?|xlsx?|pptx?)$', re.I)
LOG = logging.getLogger('attachments')


def normalize(url: str) -> str:
    p = urlsplit(url)
    path = quote(unquote(p.path), safe="/%:@!$&'()*+,;=-._~")
    return urlunsplit(('https' if p.scheme in ('', 'http', 'https') else p.scheme, p.netloc.lower(), path, p.query, ''))


def links_in(page_url: str, body: str):
    text = htmllib.unescape(body).replace('\\/', '/').replace('\\u002F', '/')
    for m in HREF_RE.finditer(text):
        link = m.group(1).strip()
        if DOC_EXT.search(urlsplit(link).path):
            yield normalize(urljoin(page_url, link))


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument('jsonl', nargs='*', type=Path, help='file <host>.jsonl đã crawl')
    p.add_argument('--max-chars', type=int, default=1000, help='chỉ xét trang có char_count < N')
    p.add_argument('--extra-urls', type=Path, help='thêm URL trang (mỗi dòng 1 URL)')
    p.add_argument('--allow-prefix', action='append', required=True, help='chỉ giữ link file bắt đầu bằng prefix này')
    p.add_argument('--delay', type=float, default=4.0)
    p.add_argument('--out', type=Path, required=True)
    args = p.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(message)s')

    pages = []
    for f in args.jsonl:
        for line in f.open(encoding='utf-8'):
            r = json.loads(line)
            if r.get('char_count', 0) < args.max_chars:
                pages.append(r['url'])
    if args.extra_urls:
        pages += [u.strip() for u in args.extra_urls.open(encoding='utf-8') if u.strip()]
    pages = list(dict.fromkeys(pages))
    LOG.info('pages to scan: %d', len(pages))

    (args.out / 'domains').mkdir(parents=True, exist_ok=True)
    (args.out / 'DONE').unlink(missing_ok=True)
    found, sinks = set(), {}
    nxt = 0.0
    for i, url in enumerate(pages, 1):
        wait = nxt - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        nxt = time.monotonic() + args.delay
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers={'User-Agent': UA}), timeout=30) as r:
                body = r.read(8 * 1024 * 1024).decode('utf-8', 'replace')
        except (urllib.error.URLError, OSError) as e:
            LOG.warning('error %s %s', url, e)
            continue
        for link in links_in(url, body):
            if link in found or not any(link.startswith(a) for a in args.allow_prefix):
                continue
            found.add(link)
            host = urlsplit(link).hostname
            if host not in sinks:
                sinks[host] = (args.out / 'domains' / f'{host}.txt').open('a', encoding='utf-8')
            sinks[host].write(link + '\n')
            sinks[host].flush()
        if i % 50 == 0:
            LOG.info('scanned=%d/%d attachments=%d', i, len(pages), len(found))
    for s in sinks.values():
        s.close()
    (args.out / 'DONE').touch()
    LOG.info('Finished: scanned=%d attachments=%d', len(pages), len(found))


if __name__ == '__main__':
    main()
