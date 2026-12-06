"""Hosts that redirect /path -> /path/ get the slash added up front (one request per URL, not two)."""
import asyncio

from content_crawler.config import Config, DomainConfig
from content_crawler.http import HttpClient, Response, with_slash
from content_crawler.store import Store


def test_with_slash():
    assert with_slash('https://a.hust.edu.vn/x/y') == 'https://a.hust.edu.vn/x/y/'
    assert with_slash('https://a.hust.edu.vn/x/y/') is None
    assert with_slash('https://a.hust.edu.vn/x/f.pdf') is None


def test_learns_trailing_slash(tmp_path):
    host = 'a.hust.edu.vn'
    config = Config(domains={host: DomainConfig(delay=0.01)})
    store = Store(tmp_path / 's.sqlite3', config.domains)
    calls = []

    async def transport(url, cfg):
        calls.append(url)
        path = url.split(host, 1)[1]
        if path == '/robots.txt':
            return Response(url, 404, {}, b'')
        if path == '/nope/':
            return Response(url, 404, {}, b'')          # this one truly has no slash
        if not path.endswith('/') and path != '/nope':
            return Response(url, 301, {'location': url + '/'}, b'')
        return Response(url, 200, {'content-type': 'text/html'}, b'<html></html>')

    client = HttpClient(store, config, transport=transport)

    async def go():
        for p in ('/a', '/b', '/c', '/nope'):
            await client.fetch(f'https://{host}{p}')
    asyncio.run(go())
    store.close()
    pages = [c.split(host, 1)[1] for c in calls if not c.endswith('robots.txt')]
    assert pages == ['/a', '/a/', '/b/', '/c/', '/nope/', '/nope']
