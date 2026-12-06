#!/usr/bin/env python3
"""Chia danh sách URL thành N phần theo host để nhiều người crawl song song.

Mỗi host chỉ thuộc đúng 1 phần (không ai crawl trùng host) và được cân bằng theo số URL.
Mỗi phần là 1 thư mục chạy được ngay bằng crawl-content.py:

    crawl_parts/part-1/
        domains/<host>.txt     # input cho content_crawler
        crawl.toml             # cấu hình chậm, lịch sự
        DONE                   # producer-done marker (danh sách tĩnh, không có producer)

Usage:
    python prepare_crawl.py data/crawl_input/urls_todo.tsv --parts 4 --out crawl_parts
    python crawl-content.py run --config crawl_parts/part-1/crawl.toml \
        --source crawl_parts/part-1 --output output_part-1 --producer-done-file crawl_parts/part-1/DONE
"""
from __future__ import annotations

import argparse
import socket
from collections import Counter, defaultdict
from pathlib import Path
from urllib.parse import urlsplit

DEFAULT_EXCLUDE = ['dlib.hust.edu.vn']  # 403 hiện tại; xử lý riêng
SLOW_HOSTS = {'hust.edu.vn': {'delay': 10, 'cooldown': 1800, 'cooldown_threshold': 1, 'max_delay': 300}}

TOML_HEAD = '''# Sinh bởi prepare_crawl.py. Crawl chậm để không bị chặn: 1 kết nối/host, các host chạy song song.
[crawler]
poll_interval = 15
export_interval = 120
export_batch = 100
status_interval = 60
max_bytes = 31457280
robots_ttl = 86400
browser_concurrency = 1
user_agent = "HustContentCrawler/1.0 (student IR project)"

[defaults]
timeout = 30
delay = 3
concurrency = 1
retry_interval = 60
retry_max = 7200
cooldown = 900
cooldown_threshold = 2
max_delay = 120
method = "http"
extractor = "auto"
browser_fallback = false
min_chars = 80
'''


def read_urls(path: Path):
    by_host = defaultdict(list)
    with path.open(encoding='utf-8') as f:
        for line in f:
            url = line.split('\t', 1)[0].strip()
            if not url.startswith('http'):
                continue  # header / blank
            host = (urlsplit(url).hostname or '').lower()
            if host:
                by_host[host].append(url)
    return by_host


def server_of(host):
    """IP của host; nhiều site HUST chung 1 server (vd scls/sme/smse/fpt...) và server
    giới hạn theo IP người crawl -> các host chung IP phải chung 1 rate limit."""
    try:
        return socket.gethostbyname(host)
    except OSError:
        return host


def split(by_host, parts, groups):
    """Greedy theo nhóm server: nhóm lớn nhất vào phần đang ít URL nhất.
    Host chung server luôn nằm cùng 1 phần (rate limit chung chỉ có hiệu lực trong 1 tiến trình)."""
    members = defaultdict(list)
    for host in by_host:
        members[groups[host]].append(host)
    buckets = [{'hosts': [], 'total': 0} for _ in range(parts)]
    for _, hosts in sorted(members.items(), key=lambda kv: -sum(len(by_host[h]) for h in kv[1])):
        b = min(buckets, key=lambda b: b['total'])
        b['hosts'] += hosts
        b['total'] += sum(len(by_host[h]) for h in hosts)
    return buckets


def toml_value(v):
    return f'"{v}"' if isinstance(v, str) else str(v).lower() if isinstance(v, bool) else str(v)


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument('urls', type=Path, help='TSV (url<TAB>...) hoặc txt mỗi dòng 1 URL')
    p.add_argument('--parts', type=int, default=4)
    p.add_argument('--out', type=Path, default=Path('crawl_parts'))
    p.add_argument('--exclude-host', action='append', default=None,
                   help=f'bỏ host (mặc định: {DEFAULT_EXCLUDE}); truyền "" để không bỏ host nào')
    p.add_argument('--limit-per-host', type=int, help='chỉ lấy N URL đầu mỗi host (để chạy thử)')
    p.add_argument('--by-url', action='store_true',
                   help='chia URL của MỌI host đều cho các phần (round-robin) thay vì chia theo host. '
                        'Dùng cho nhóm host chung 1 server quá lớn (part-1: hust.edu.vn + 10 site), '
                        'mỗi người chạy từ máy/IP của mình; mọi host chung server nhận delay của host chậm nhất.')
    p.add_argument('--names', help='tên thư mục các phần, phân tách bằng dấu phẩy (vd huy,hieu,vietanh,lam)')
    args = p.parse_args(argv)

    exclude = {h for h in (args.exclude_host if args.exclude_host is not None else DEFAULT_EXCLUDE) if h}
    by_host = {h: u[:args.limit_per_host] if args.limit_per_host else u
               for h, u in read_urls(args.urls).items() if h not in exclude}
    if not by_host:
        raise SystemExit('Không có URL nào')

    names = args.names.split(',') if args.names else [f'part-{i}' for i in range(1, args.parts + 1)]
    if len(names) != args.parts:
        raise SystemExit('--names phải có đúng --parts tên')
    groups = {h: server_of(h) for h in by_host}
    shared = Counter(groups.values())
    group_delay = {}
    for h, opts in SLOW_HOSTS.items():
        if h in groups:
            group_delay[groups[h]] = max(group_delay.get(groups[h], 0), opts['delay'])
    if args.by_url:
        slices = [{h: sorted(u)[i::args.parts] for h, u in by_host.items()} for i in range(args.parts)]
        buckets = [{'hosts': [h for h in sl if sl[h]], 'total': sum(map(len, sl.values())), 'urls': sl} for sl in slices]
    else:
        buckets = [dict(b, urls=by_host) for b in split(by_host, args.parts, groups)]
    for name, bucket in zip(names, buckets):
        part = args.out / name
        domains = part / 'domains'
        domains.mkdir(parents=True, exist_ok=True)
        lines = [TOML_HEAD]
        for host in sorted(bucket['hosts']):
            (domains / f'{host}.txt').write_text(''.join(u + '\n' for u in bucket['urls'][host]), encoding='utf-8')
            lines.append(f'\n[domains."{host}"]')
            if shared[groups[host]] > 1:
                lines.append(f'rate_group = "{groups[host]}"')
            opts = dict(SLOW_HOSTS.get(host, {}))
            if args.by_url and groups[host] in group_delay:
                opts.setdefault('delay', group_delay[groups[host]])
                opts.setdefault('max_delay', 300)
            for k, v in opts.items():
                lines.append(f'{k} = {toml_value(v)}')
        (part / 'crawl.toml').write_text('\n'.join(lines) + '\n', encoding='utf-8')
        (part / 'DONE').touch()
        biggest = max(bucket['hosts'], key=lambda h: len(bucket['urls'][h]))
        print(f'{part}: {bucket["total"]:>6} URL, {len(bucket["hosts"]):>3} host (lớn nhất: {biggest} {len(bucket["urls"][biggest])})')
    if exclude:
        print('Đã bỏ host:', ', '.join(sorted(exclude)))


if __name__ == '__main__':
    main()
