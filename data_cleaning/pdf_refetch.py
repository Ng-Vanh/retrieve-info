#!/usr/bin/env python3
"""Tải lại các PDF đã crawl và lưu text THEO TRANG (crawler cũ nối các trang lại, mất ranh giới trang).

Có ranh giới trang mới bỏ được header/footer lặp và số trang (xem pdf_pages.py).
Lịch sự như crawler: gom host theo IP (server dùng chung), mỗi IP một luồng, nghỉ --delay giữa
các request (--shared-delay cho server đông host). Chạy tiếp được: file đã có thì bỏ qua.

Usage:
    python -m data_cleaning.pdf_refetch data/crawled/all_with_hf --cache ~/vibesearch_crawl/pdf_pages \
        [--wait-for "crawl_parts_p1/lam_missing/"]
"""
from __future__ import annotations

import argparse
import glob
import hashlib
import json
import logging
import os
import socket
import subprocess
import threading
import time
import urllib.error
import urllib.request
from collections import defaultdict
from pathlib import Path
from urllib.parse import urlsplit

UA = 'HustContentCrawler/1.0 (student IR project)'
MAX_BYTES = 30 * 1024 * 1024
MAX_PAGES = 200
LOG = logging.getLogger('pdf_refetch')


def cache_path(cache: Path, url: str) -> Path:
    return cache / (hashlib.sha1(url.encode()).hexdigest() + '.json')


def pdf_urls(src: str) -> list[str]:
    urls = []
    for f in sorted(glob.glob(os.path.join(src, '*.jsonl'))):
        for line in open(f, encoding='utf-8'):
            r = json.loads(line)
            if r.get('doc_type') == 'pdf':
                urls.append(r.get('final_url') or r['url'])
    return list(dict.fromkeys(urls))


def pages_of(body: bytes) -> dict:
    import pymupdf as fitz
    with fitz.open(stream=body, filetype='pdf') as doc:
        if doc.needs_pass:
            raise ValueError('password-protected')
        pages = [p.get_text('text') for p in doc.pages(0, min(doc.page_count, MAX_PAGES))]
        return {'pages': pages, 'page_count': doc.page_count, 'metadata': doc.metadata or {}}


def busy(pattern: str | None) -> bool:
    if not pattern:
        return False
    out = subprocess.run(['ps', '-eo', 'args'], capture_output=True, text=True).stdout
    return any('crawl-content.py run' in l and pattern in l for l in out.splitlines())


def worker(ip, urls, cache, delay, wait_pattern, stats, lock):
    while busy(wait_pattern):  # another crawl is using this server: do not double the load
        time.sleep(60)
    for url in urls:
        target = cache_path(cache, url)
        if target.exists():
            continue
        t0 = time.monotonic()
        try:
            req = urllib.request.Request(url, headers={'User-Agent': UA})
            with urllib.request.urlopen(req, timeout=90) as r:
                body = r.read(MAX_BYTES + 1)
            if len(body) > MAX_BYTES:
                raise ValueError('too large')
            if not body.startswith(b'%PDF'):
                raise ValueError('not a PDF (anti-flood or error page?)')
            data = pages_of(body)
            data['url'] = url
            tmp = target.with_suffix('.tmp')
            with open(tmp, 'w', encoding='utf-8') as fh:
                fh.write(json.dumps(data, ensure_ascii=False))
                fh.flush()
                os.fsync(fh.fileno())  # không để file rỗng nếu máy/tiến trình dừng ngay sau rename
            os.replace(tmp, target)
            key = 'ok'
        except urllib.error.HTTPError as e:
            key = f'http_{e.code}'
            if e.code == 429:
                time.sleep(600)
        except Exception as e:  # network / bad PDF: logged, not fatal
            key = 'error'
            LOG.warning('fail %s %s', url, e)
        with lock:
            stats[key] += 1
            done = sum(stats.values())
            if done % 50 == 0:
                LOG.info('progress %s', dict(stats))
        time.sleep(max(0.0, delay - (time.monotonic() - t0)))


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument('src')
    p.add_argument('--cache', type=Path, required=True)
    p.add_argument('--delay', type=float, default=3.0)
    p.add_argument('--shared-delay', type=float, default=10.0, help='delay for an IP hosting >=3 crawled hosts')
    p.add_argument('--exclude-host', action='append', default=[], help='bỏ qua host (vd server đang không truy cập được)')
    p.add_argument('--wait-for', help='wait while a crawl-content.py run whose args contain this is alive (shared servers only)')
    args = p.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(message)s')
    args.cache.mkdir(parents=True, exist_ok=True)

    urls = pdf_urls(args.src)
    todo = [u for u in urls if not cache_path(args.cache, u).exists() and urlsplit(u).hostname not in args.exclude_host]
    LOG.info('pdf urls=%d cached=%d todo=%d', len(urls), len(urls) - len(todo), len(todo))
    by_host = defaultdict(list)
    for u in todo:
        by_host[urlsplit(u).hostname].append(u)
    by_ip, hosts_of = defaultdict(list), defaultdict(set)
    for host, us in by_host.items():
        try:
            ip = socket.gethostbyname(host)
        except OSError:
            ip = host
        by_ip[ip] += us
        hosts_of[ip].add(host)
    stats, lock, threads = defaultdict(int), threading.Lock(), []
    for ip, us in by_ip.items():
        shared = len(hosts_of[ip]) >= 3
        t = threading.Thread(target=worker, args=(ip, us, args.cache, args.shared_delay if shared else args.delay,
                                                  args.wait_for if shared else None, stats, lock), daemon=True)
        t.start()
        threads.append(t)
        LOG.info('ip=%s hosts=%d pdfs=%d shared=%s', ip, len(hosts_of[ip]), len(us), shared)
    for t in threads:
        t.join()
    LOG.info('Finished %s', dict(stats))


if __name__ == '__main__':
    main()
