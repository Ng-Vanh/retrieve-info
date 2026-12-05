"""Follow upstream text exports without writing its files or opening its databases."""
from __future__ import annotations

import hashlib
import logging
import os
from pathlib import Path
import re
from urllib.parse import urlsplit, urlunsplit

LOG = logging.getLogger(__name__)


def validate_url(value: str, hosts) -> tuple[str | None, str | None, str | None]:
    value = value.strip().lstrip('\ufeff')
    try:
        p = urlsplit(value)
        host = (p.hostname or '').encode('idna').decode('ascii').lower()
        if host not in hosts:
            return None, host, 'outside_scope'
        if p.scheme not in {'http','https'} or p.username or p.password or p.port not in {None,80,443}:
            return value, host, 'invalid_scheme_credentials_or_port'
        if re.search(r'\s|[\x00-\x1f\x7f\\]', value) or re.search(r'%(?![0-9a-fA-F]{2})', value):
            return value, host, 'invalid_url_characters'
        if len(value) > 8192:
            return value, host, 'url_too_long'
        return urlunsplit((p.scheme,p.netloc,p.path or '/',p.query,'')), host, None
    except (ValueError,UnicodeError):
        return None, None, 'invalid_url'


def ingest(store, source: Path, hosts) -> int:
    added = 0
    for expected in hosts:
        path = source/'domains'/f'{expected}.txt'
        try:
            with path.open('rb') as stream:
                stat = os.fstat(stream.fileno())
                old = store.source(path.resolve())
                offset = old.get('offset', 0)
                # Detect replacement/truncation, including a changed boundary at the previous cursor.
                stream.seek(max(0,offset-128))
                boundary = hashlib.sha256(stream.read(min(offset,128))).hexdigest()
                if old.get('inode') != stat.st_ino or stat.st_size < offset or old.get('boundary') != boundary:
                    offset = 0
                stream.seek(offset)
                with store.db:
                    while True:
                        raw = stream.readline(65538)
                        if not raw or not raw.endswith(b'\n'):
                            break  # Leave partial UTF-8/line for the next polling cycle.
                        if len(raw)>65536:
                            raise ValueError(f'Input line too long: {path}')
                        value = raw.decode('utf-8-sig').strip()
                        if value:
                            url, host, error = validate_url(value, hosts)
                            if host != expected:
                                error = 'wrong_domain_file_or_outside_scope'
                                url = None
                            if url:
                                cur = store.db.execute('INSERT OR IGNORE INTO urls(url,domain,created_at,updated_at) '
                                                       "VALUES(?,?,strftime('%s','now'),strftime('%s','now'))", (url, host))
                                added += cur.rowcount
                                if error and cur.rowcount:
                                    store.db.execute("UPDATE urls SET status='FAILED_PERMANENT',error=? WHERE url=?", (error,url))
                            elif error:
                                store.db.execute('INSERT OR IGNORE INTO rejections VALUES(?,?)',(value,error))
                        offset = stream.tell()
                    stream.seek(max(0,offset-128))
                    boundary = hashlib.sha256(stream.read(min(offset,128))).hexdigest()
                    store.save_source(path.resolve(), {'offset':offset,'inode':stat.st_ino,'boundary':boundary})
        except FileNotFoundError:
            continue
    return added


def input_caught_up(store, source: Path, hosts) -> bool:
    for host in hosts:
        path=source/'domains'/f'{host}.txt'
        try:
            state=store.source(path.resolve())
            stat=path.stat()
            if state.get('offset')!=stat.st_size or state.get('inode')!=stat.st_ino:return False
        except FileNotFoundError:return False
    return True


def producer_finished(source: Path, marker: Path | None = None) -> bool:
    if marker is not None:
        return marker.is_file()
    try:
        # Streaming scan: do not mistake an earlier run's Finished for the current run.
        finished = False
        with (source/'crawl.log').open(encoding='utf-8') as stream:
            for line in stream:
                if not line.endswith('\n'):
                    break
                if ' exact hosts; phase 1: sitemap discovery' in line:
                    finished = False
                elif ' INFO Finished: ' in line or line.startswith('Finished: '):
                    finished = True
        return finished
    except FileNotFoundError:
        return False
