"""Hosts sharing a rate_group (same server IP) must share one request clock."""
import asyncio
import time

from content_crawler.config import Config, DomainConfig
from content_crawler.http import HttpClient, Response
from content_crawler.store import Store


def run(tmp_path, group):
    hosts = ['a.hust.edu.vn', 'b.hust.edu.vn']
    cfg = {h: DomainConfig(delay=0.2, rate_group=group) for h in hosts}
    config = Config(domains=cfg)
    store = Store(tmp_path / f'{group}.sqlite3', config.domains)
    times = []

    async def transport(url, c):
        times.append(time.monotonic())
        return Response(url, 200, {'content-type': 'text/plain'}, b'')

    client = HttpClient(store, config, transport=transport)

    async def go():
        await asyncio.gather(*(client.raw(f'https://{h}/{i}', h) for h in hosts for i in range(3)))
    asyncio.run(go())
    store.close()
    times.sort()
    return min(b - a for a, b in zip(times, times[1:]))


def test_shared_group_is_spaced(tmp_path):
    assert run(tmp_path, 'srv1') >= 0.18          # 6 requests, one clock


def test_separate_hosts_run_in_parallel(tmp_path):
    assert run(tmp_path, None) < 0.1               # a and b interleave freely
