"""SQLite is authoritative. JSON files are replaceable, streaming snapshots."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import sqlite3
import time

STATES = ('PENDING', 'PROCESSING', 'SUCCESS', 'RETRY', 'FAILED_PERMANENT')


class Store:
    def __init__(self, path: Path, hosts):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(path, timeout=10)
        self.db.row_factory = sqlite3.Row
        if self.db.execute('PRAGMA user_version').fetchone()[0]>1:
            self.db.close()
            raise ValueError('Content database schema is newer than this crawler')
        self.db.executescript('''
            PRAGMA journal_mode=WAL;
            PRAGMA synchronous=FULL;
            PRAGMA foreign_keys=ON;
            CREATE TABLE IF NOT EXISTS domains (
                host TEXT PRIMARY KEY, cooldown_until REAL NOT NULL DEFAULT 0,
                failures INTEGER NOT NULL DEFAULT 0, delay REAL NOT NULL DEFAULT 0,
                next_request REAL NOT NULL DEFAULT 0);
            CREATE TABLE IF NOT EXISTS urls (
                url TEXT PRIMARY KEY, domain TEXT NOT NULL REFERENCES domains(host),
                status TEXT NOT NULL DEFAULT 'PENDING'
                    CHECK(status IN ('PENDING','PROCESSING','SUCCESS','RETRY','FAILED_PERMANENT')),
                attempts INTEGER NOT NULL DEFAULT 0, next_retry REAL NOT NULL DEFAULT 0,
                error TEXT, http_status INTEGER, not_found_count INTEGER NOT NULL DEFAULT 0,
                created_at REAL NOT NULL, updated_at REAL NOT NULL, last_crawl REAL,
                content TEXT, title TEXT, method TEXT, fetch_method TEXT, final_url TEXT,
                content_hash TEXT, quality TEXT,
                CHECK(status != 'SUCCESS' OR (content IS NOT NULL AND length(trim(content)) > 0)));
            CREATE INDEX IF NOT EXISTS ready_urls ON urls(domain,status,next_retry);
            CREATE INDEX IF NOT EXISTS content_hashes ON urls(content_hash);
            CREATE TABLE IF NOT EXISTS sources (path TEXT PRIMARY KEY, state TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS rejections (url TEXT PRIMARY KEY, reason TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS robots (
                origin TEXT PRIMARY KEY, body TEXT NOT NULL, mode TEXT NOT NULL,
                expires REAL NOT NULL);
            PRAGMA user_version=1;
        ''')
        with self.db:
            self.db.executemany('INSERT OR IGNORE INTO domains(host) VALUES (?)', ((h,) for h in hosts))
            self.db.execute("UPDATE urls SET status='PENDING' WHERE status='PROCESSING'")
        self.dirty = set(hosts)  # Rebuild missing/stale exports on every restart.

    def enqueue(self, url, host, now=None):
        now = time.time() if now is None else now
        with self.db:
            return self.db.execute('INSERT OR IGNORE INTO urls(url,domain,created_at,updated_at) VALUES(?,?,?,?)',
                                   (url, host, now, now)).rowcount

    def row(self, url):
        return self.db.execute('SELECT * FROM urls WHERE url=?', (url,)).fetchone()

    def claim(self, host, now):
        with self.db:
            row = self.db.execute("SELECT * FROM urls WHERE domain=? AND status IN ('PENDING','RETRY') "
                                  "AND next_retry<=? ORDER BY CASE "
                                  "WHEN status='RETRY' AND (error IS NULL OR error NOT LIKE 'quality:%') THEN 0 "
                                  "WHEN status='PENDING' THEN 1 ELSE 2 END,next_retry,created_at,rowid LIMIT 1", (host, now)).fetchone()
            if row is None:
                return None
            self.db.execute("UPDATE urls SET status='PROCESSING',attempts=attempts+1,last_crawl=?,updated_at=? WHERE url=?",
                            (now, now, row['url']))
            return self.row(row['url'])

    def success(self, url, text, *, title, method, fetch_method, final_url, now=None, quality=None):
        if not text.strip():raise ValueError('Cannot save empty content as SUCCESS')
        now = time.time() if now is None else now
        # Content and SUCCESS are one atomic UPDATE/transaction (never separate commits).
        with self.db:
            self.db.execute("UPDATE urls SET content=?,title=?,method=?,fetch_method=?,final_url=?,content_hash=?,"
                            "quality=?,status='SUCCESS',error=NULL,http_status=200,updated_at=?,next_retry=0 WHERE url=?",
                            (text, title, method, fetch_method, final_url, hashlib.sha256(text.encode()).hexdigest(),
                             json.dumps(quality or {}, ensure_ascii=False), now, url))
        self.dirty.add(self.row(url)['domain'])

    def retry(self, url, reason, next_retry, *, status=None, now=None, not_found=False):
        with self.db:
            self.db.execute("UPDATE urls SET status='RETRY',error=?,next_retry=?,http_status=?,updated_at=?,"
                            'not_found_count=not_found_count+? WHERE url=?',
                            (reason, next_retry, status, time.time() if now is None else now, int(not_found), url))

    def permanent(self, url, reason, *, status=None, now=None):
        with self.db:
            self.db.execute("UPDATE urls SET status='FAILED_PERMANENT',error=?,http_status=?,updated_at=? WHERE url=?",
                            (reason, status, time.time() if now is None else now, url))

    def fail_host(self, host, reason, now=None):
        with self.db:
            return self.db.execute("UPDATE urls SET status='FAILED_PERMANENT',error=?,updated_at=? "
                                   "WHERE domain=? AND status IN ('PENDING','RETRY','PROCESSING')",
                                   (reason, time.time() if now is None else now, host)).rowcount

    def domain(self, host):
        return self.db.execute('SELECT * FROM domains WHERE host=?', (host,)).fetchone()

    def domain_update(self, host, **values):
        allowed = {'cooldown_until', 'failures', 'delay', 'next_request'}
        if not values or not values.keys() <= allowed:
            raise ValueError('Unknown domain state field')
        with self.db:
            self.db.execute('UPDATE domains SET '+','.join(k+'=?' for k in values)+' WHERE host=?', (*values.values(), host))

    def counts(self, host):
        result = {s:0 for s in STATES}
        result.update(dict(self.db.execute('SELECT status,count(*) FROM urls WHERE domain=? GROUP BY status', (host,))))
        result['total'] = sum(result.values())
        return result

    def unfinished(self, hosts):
        return sum(sum(self.counts(h)[s] for s in ('PENDING','PROCESSING','RETRY')) for h in hosts)

    def source(self, path):
        row = self.db.execute('SELECT state FROM sources WHERE path=?', (str(path),)).fetchone()
        return json.loads(row[0]) if row else {}

    def save_source(self, path, state):
        self.db.execute('INSERT OR REPLACE INTO sources VALUES(?,?)', (str(path), json.dumps(state)))

    def robot(self, origin):
        return self.db.execute('SELECT * FROM robots WHERE origin=?', (origin,)).fetchone()

    def save_robot(self, origin, body, mode, expires):
        with self.db:
            self.db.execute('INSERT OR REPLACE INTO robots VALUES(?,?,?,?)', (origin, body, mode, expires))

    def export(self, output: Path, hosts=None):
        output.mkdir(parents=True, exist_ok=True)
        for host in sorted(self.dirty if hosts is None else hosts):
            target = output / f'{host}.json'
            temporary = target.with_suffix('.json.tmp')
            with temporary.open('w', encoding='utf-8', newline='\n') as stream:
                stream.write('{\n')
                first = True
                for url, text in self.db.execute("SELECT url,content FROM urls WHERE domain=? AND status='SUCCESS' ORDER BY url", (host,)):
                    if not first:
                        stream.write(',\n')
                    stream.write(json.dumps(url, ensure_ascii=False)+': '+json.dumps(text, ensure_ascii=False))
                    first = False
                stream.write('\n}\n')
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, target)
            self._export_jsonl(output, host)
            if os.name == 'posix':
                fd = os.open(output, os.O_RDONLY)
                try:
                    os.fsync(fd)
                finally:
                    os.close(fd)
            self.dirty.discard(host)

    def _export_jsonl(self, output: Path, host):
        """Same schema as the HF dataset (ngvanh22/hust_dataset) plus doc_type."""
        target = output / f'{host}.jsonl'
        temporary = target.with_suffix('.jsonl.tmp')
        with temporary.open('w', encoding='utf-8', newline='\n') as stream:
            for row in self.db.execute("SELECT url,title,content,final_url,content_hash,method,quality,updated_at "
                                       "FROM urls WHERE domain=? AND status='SUCCESS' ORDER BY url", (host,)):
                quality = json.loads(row['quality'] or '{}')
                stream.write(json.dumps({
                    'url': row['url'], 'domain': host, 'title': row['title'] or '', 'content': row['content'],
                    'final_url': row['final_url'], 'content_hash': row['content_hash'],
                    'char_count': len(row['content']), 'method': row['method'],
                    'doc_type': quality.get('doc_type', 'html'), 'updated_at': row['updated_at'],
                }, ensure_ascii=False) + '\n')
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, target)

    def close(self):
        self.db.close()
