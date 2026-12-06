#!/usr/bin/env python3
"""Tìm URL hiện có của 1 host bằng BFS chậm, giới hạn độ sâu (cho site không có sitemap).

Dùng khi danh sách URL cũ đã chết nhiều (vd research, ctt). Ghi URL ra
`<out>/domains/<host>.txt` theo kiểu nối tiếp (append), nên có thể chạy content crawler
song song: crawler tự đọc phần mới. Khi BFS xong sẽ tạo file `<out>/DONE`
(dùng làm --producer-done-file cho crawl-content.py).

- Chỉ theo link cùng host; tôn trọng robots.txt; 1 request / --delay giây.
- Bỏ URL rác bằng đúng luật của data/clean_urls.py (tag, phân trang, tìm kiếm, feed...).
- Không tải file tài liệu (pdf/docx...) khi BFS, chỉ ghi URL để crawler tải.
- --skip-file: bỏ URL đã crawl (txt mỗi dòng 1 URL, hoặc thư mục chứa *.jsonl).

Usage:
    python discover_urls.py https://research.hust.edu.vn/ --out recrawl/research --max-depth 3
    python discover_urls.py 'https://e.hust.edu.vn/students/news?page={page}' --pages 285 \
        --max-depth 1 --out recrawl/ehust      # tin tức eHUST (thay thế ctt.hust.edu.vn)
"""
from __future__ import annotations

import argparse
import glob
import json
import logging
import os
import sys
import time
import urllib.error
import urllib.request
from collections import deque
from pathlib import Path
from urllib.parse import urljoin, urlsplit, urlunsplit
from urllib.robotparser import RobotFileParser

from lxml import html

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), 'data'))
from clean_urls import classify, fetch_url  # noqa: E402

LOG = logging.getLogger('discover')
UA = 'HustContentCrawler/1.0 (student IR project)'


def load_skip(paths):
    keys = set()
    for p in paths:
        files = glob.glob(os.path.join(p, '*.jsonl')) if os.path.isdir(p) else [p]
        for f in files:
            for line in open(f, encoding='utf-8'):
                line = line.strip()
                if not line:
                    continue
                if line.startswith('{'):
                    r = json.loads(line)
                    cands = [r.get('url'), r.get('final_url')]
                else:
                    cands = [line.split('\t')[0]]
                keys.update(k for k in (classify(u)[1] for u in cands if u) if k)
    return keys


class Fetcher:
    def __init__(self, delay, timeout=25):
        self.delay, self.timeout, self.next = delay, timeout, 0.0

    def get(self, url, any_body=False):
        wait = self.next - time.monotonic()
        if wait > 0:
            time.sleep(wait)
        self.next = time.monotonic() + self.delay
        req = urllib.request.Request(url, headers={'User-Agent': UA})
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as r:
                ctype = r.headers.get('content-type', '')
                body = r.read(5 * 1024 * 1024) if any_body or 'html' in ctype else b''
                return r.status, r.geturl(), ctype, body
        except urllib.error.HTTPError as e:
            return e.code, url, '', b''
        except Exception as e:  # timeouts, DNS, TLS
            LOG.warning('error %s %s', url, e)
            return None, url, '', b''


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument('start', nargs='+', help='URL bắt đầu (cùng 1 host); có thể chứa {page} khi dùng --pages')
    p.add_argument('--pages', type=int, help='trang danh sách 1..N: thay {page} trong URL bắt đầu '
                   '(vd https://e.hust.edu.vn/students/news?page={page} --pages 285 --max-depth 1)')
    p.add_argument('--out', type=Path, required=True)
    p.add_argument('--max-depth', type=int, default=3)
    p.add_argument('--max-pages', type=int, default=5000, help='số trang HTML tối đa tải khi BFS')
    p.add_argument('--delay', type=float, default=4.0)
    p.add_argument('--skip-file', action='append', default=[])
    args = p.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(message)s')

    if args.pages:
        args.start = [s.replace('{page}', str(n)) for s in args.start for n in range(1, args.pages + 1)]
    host = urlsplit(args.start[0]).hostname
    assert all(urlsplit(s).hostname == host for s in args.start), 'các URL bắt đầu phải cùng host'
    out = args.out / 'domains' / f'{host}.txt'
    out.parent.mkdir(parents=True, exist_ok=True)
    done_marker = args.out / 'DONE'
    done_marker.unlink(missing_ok=True)

    robots = RobotFileParser()
    fetch = Fetcher(args.delay)
    status, _, ctype, body = fetch.get(f'https://{host}/robots.txt', any_body=True)
    text = body.decode('utf-8', 'replace') if status == 200 else ''
    if '<html' in text[:2000].lower():
        text = ''  # soft-404 page served as robots.txt -> no rules
    robots.parse(text.splitlines())  # 404 / empty -> allow all

    skip = load_skip(args.skip_file)
    seen, emitted = set(), set(out.read_text(encoding='utf-8').split() if out.exists() else [])
    queue = deque()
    for s in args.start:
        reason, key, _, _ = classify(s)
        key = key or s
        seen.add(key)
        queue.append((s, 0))
    pages = 0
    with out.open('a', encoding='utf-8') as sink:
        def emit(url, key):
            if key not in skip and url not in emitted:
                emitted.add(url)
                sink.write(url + '\n')
                sink.flush()

        while queue and pages < args.max_pages:
            url, depth = queue.popleft()
            if not robots.can_fetch(UA, url):
                continue
            status, final, ctype, body = fetch.get(url)
            pages += 1
            if status != 200 or urlsplit(final).hostname != host:
                continue
            _, fkey, _, dt = classify(final)
            if fkey:
                emit(fetch_url(final, fkey), fkey)
            if 'html' not in ctype or depth >= args.max_depth or not body:
                continue
            try:
                tree = html.fromstring(body)
            except Exception:
                continue
            for href in tree.xpath('//a/@href'):
                link = urljoin(final, href.strip())
                sp = urlsplit(link)
                if sp.scheme not in ('http', 'https') or sp.hostname != host:
                    continue
                link = urlunsplit((sp.scheme, sp.netloc, sp.path, sp.query, ''))
                reason, key, _, dt = classify(link)
                if reason or key in seen:
                    continue
                seen.add(key)
                if dt != 'html' or depth + 1 >= args.max_depth:
                    # documents and deepest-level pages: list only, the content crawler downloads them
                    # (fetching them here would just double the requests to the site)
                    emit(fetch_url(link, key), key)
                else:
                    queue.append((link, depth + 1))
            if pages % 50 == 0:
                LOG.info('pages=%d queue=%d emitted=%d', pages, len(queue), len(emitted))
    done_marker.touch()
    LOG.info('Finished: pages=%d emitted=%d queue_left=%d', pages, len(emitted), len(queue))


if __name__ == '__main__':
    main()
