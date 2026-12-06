#!/usr/bin/env python3
"""Gộp các file <host>.jsonl từ nhiều lần crawl / nhiều người thành 1 bộ sạch.

- Bỏ trùng theo URL chuẩn hóa (data/clean_urls.py: http/https, www, "/" cuối...), giữ bản mới nhất.
- Bỏ trùng theo content_hash (cùng nội dung ở 2 URL), giữ URL ngắn hơn.
- Ghi `<out>/<host>.jsonl` + `<out>/stats.json`.

Usage:
    python merge_crawled.py --out data/crawled/merged  output_part-2 output_p1_huy ... hf_dataset/data
"""
from __future__ import annotations

import argparse
import glob
import json
import os
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), 'data'))
from clean_urls import normalize  # noqa: E402
from content_crawler.documents import bad_title, title_from_url  # noqa: E402
from urllib.parse import urlencode, urlunsplit  # noqa: E402


def key(url: str) -> str:
    try:
        host, path, q = normalize(url)
    except ValueError:
        return url
    return urlunsplit(('https', host, path, urlencode(sorted(q)), ''))


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument('dirs', nargs='+', help='thư mục chứa *.jsonl (hoặc file .jsonl)')
    p.add_argument('--out', type=Path, required=True)
    args = p.parse_args(argv)

    by_url, read, sources = {}, 0, Counter()
    for d in args.dirs:
        files = [d] if d.endswith('.jsonl') else sorted(glob.glob(os.path.join(d, '*.jsonl')))
        for f in files:
            for line in open(f, encoding='utf-8'):
                if not line.strip():
                    continue
                r = json.loads(line)
                if not r.get('content'):
                    continue
                read += 1
                sources[d] += 1
                r.setdefault('doc_type', 'html')
                r.setdefault('char_count', len(r['content']))
                if r['doc_type'] != 'html' and bad_title(r.get('title') or ''):
                    r['title'] = title_from_url(r['url'])  # fix titles crawled before the fix
                k = key(r.get('final_url') or r['url'])
                old = by_url.get(k)
                if old is None or (r.get('updated_at') or 0) > (old.get('updated_at') or 0):
                    by_url[k] = r
    by_hash = {}
    for r in by_url.values():
        h = r.get('content_hash') or hash(r['content'])
        old = by_hash.get(h)
        if old is None or len(r['url']) < len(old['url']):
            by_hash[h] = r

    args.out.mkdir(parents=True, exist_ok=True)
    for f in args.out.glob('*.jsonl'):
        f.unlink()
    hosts, types = Counter(), Counter()
    sinks = {}
    for r in sorted(by_hash.values(), key=lambda r: r['url']):
        host = r.get('domain') or r['url'].split('/')[2]
        if host not in sinks:
            sinks[host] = (args.out / f'{host}.jsonl').open('w', encoding='utf-8')
        sinks[host].write(json.dumps(r, ensure_ascii=False) + '\n')
        hosts[host] += 1
        types[r['doc_type']] += 1
    for s in sinks.values():
        s.close()
    stats = {'read': read, 'unique_url': len(by_url), 'unique_content': len(by_hash),
             'by_source': dict(sources), 'by_doc_type': dict(types), 'by_host': dict(hosts.most_common())}
    (args.out / 'stats.json').write_text(json.dumps(stats, ensure_ascii=False, indent=1), encoding='utf-8')
    print(f"đọc {read:,} bản ghi -> {len(by_url):,} URL khác nhau -> {len(by_hash):,} nội dung khác nhau, "
          f"{len(hosts)} host; loại: {dict(types)}")


if __name__ == '__main__':
    main()
