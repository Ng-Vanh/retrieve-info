#!/usr/bin/env python3
"""Two-phase, exact-host sitemap/BFS crawler. Run with --help for options."""
from __future__ import annotations

import argparse
import asyncio
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
import gzip
from html.parser import HTMLParser
import io
import ipaddress
import json
import logging
import math
from pathlib import Path
import re
import sqlite3
import sys
import time
import zlib
from typing import Any
from urllib.parse import parse_qsl, quote, unquote, urlencode, urljoin, urlsplit, urlunsplit
from urllib.robotparser import RobotFileParser

try:
    import aiohttp
    from defusedxml import ElementTree as SafeET
    from defusedxml.common import DefusedXmlException
    from xml.etree.ElementTree import ParseError
except ImportError as exc:
    raise SystemExit("Missing dependency. Run: python -m pip install -r requirements.txt") from exc

LOG = logging.getLogger("crawl-url")
TRACKING = {"fbclid", "gclid", "dclid", "msclkid", "mc_cid", "mc_eid", "_ga", "_gl"}
STATIC = {
    ".jpg", ".jpeg", ".png", ".gif", ".webp", ".svg", ".ico", ".avif", ".bmp",
    ".mp4", ".mp3", ".avi", ".mov", ".webm", ".wav", ".ogg", ".m4a", ".m4v",
    ".css", ".js", ".mjs", ".map", ".woff", ".woff2", ".ttf", ".eot", ".otf",
    ".zip", ".gz", ".tar", ".rar", ".7z", ".bz2", ".xz", ".pdf", ".doc",
    ".docx", ".xls", ".xlsx", ".ppt", ".pptx", ".exe", ".dmg", ".iso",
}
SITEMAP_NS = "http://www.sitemaps.org/schemas/sitemap/0.9"


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def canonical_host(host: str) -> str:
    if ":" in host:
        return str(ipaddress.IPv6Address(host))
    result = host.encode("idna").decode("ascii").lower()
    if not re.fullmatch(r"[a-z0-9_.-]+", result) or not result.strip("."):
        raise ValueError("Invalid hostname")
    return result


def normalize_url(value: str, base: str | None = None, host: str | None = None) -> str | None:
    """Canonicalize safely without merging HTTP/HTTPS or meaningful query values."""
    try:
        value = value.strip()
        if not value or re.search(r"[\x00-\x1f\x7f\\]", value):
            return None
        parts = urlsplit(urljoin(base, value) if base else value)
        if parts.scheme.lower() not in {"http", "https"} or not parts.hostname:
            return None
        hostname = canonical_host(parts.hostname)
        if host is not None and hostname != host:
            return None
        if parts.username is not None or parts.password is not None:
            return None
        port = parts.port  # Also validates malformed/out-of-range ports.
        scheme = parts.scheme.lower()
        netloc = f"[{hostname}]" if ":" in hostname else hostname
        if port is not None and port != (443 if scheme == "https" else 80):
            netloc += f":{port}"
        path = quote(parts.path or "/", safe="/%:@!$&'()*+,;=-._~")
        # Decode only RFC 3986 unreserved bytes; reserved bytes can change routing.
        path = re.sub(r"%([0-9a-fA-F]{2})", lambda m: chr(int(m[1], 16))
                      if chr(int(m[1], 16)) in "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-._~"
                      else "%" + m[1].upper(), path)
        # RFC-style dot segment removal, preserving repeated and trailing slashes.
        segments: list[str] = []
        for segment in path.split("/"):
            if segment == "..":
                if len(segments) > 1:
                    segments.pop()
            elif segment != ".":
                segments.append(segment)
        if path.endswith(("/.", "/..")):
            segments.append("")
        path = "/".join(segments) or "/"
        params = parse_qsl(parts.query, keep_blank_values=True)
        params = [(k, v) for k, v in params if not k.lower().startswith("utm_") and k.lower() not in TRACKING]
        # Preserve order and duplicate parameters: some applications depend on them.
        return urlunsplit((scheme, netloc, path, urlencode(params), ""))
    except (ValueError, UnicodeError):
        return None


def is_static(url: str) -> bool:
    return Path(unquote(urlsplit(url).path).lower()).suffix in STATIC


def read_seeds(path: Path) -> dict[str, list[str]]:
    seeds: dict[str, list[str]] = {}
    for number, line in enumerate(path.read_text(encoding="utf-8-sig").splitlines(), 1):
        value = line.strip()
        if not value or value.startswith("#"):
            continue
        if "://" not in value:
            value = "https://" + value
        url = normalize_url(value)
        if url is None:
            raise ValueError(f"Invalid seed on line {number}: {line!r}")
        host = canonical_host(urlsplit(url).hostname or "")
        if url not in seeds.setdefault(host, []):
            seeds[host].append(url)
    if not seeds:
        raise ValueError("Seed file is empty")
    return seeds


@dataclass
class Config:
    seeds: Path = Path("seed_url.txt")
    output: Path = Path("output")
    concurrency: int = 5
    per_domain: int = 2
    timeout: float = 20
    retries: int = 2
    backoff: float = 1
    rate_limit: float = 1
    max_depth: int | None = None
    max_urls: int | None = None
    query_variants: int = 100
    max_page: int = 1000
    calendar_variants: int = 120
    path_repeats: int = 3
    max_sitemaps: int = 10000
    max_bytes: int = 20 * 1024 * 1024
    max_url_length: int = 4096
    user_agent: str = "ExactHostCrawler/1.0"
    resume: bool = False


def write_json(path: Path, value: Any) -> None:
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temporary.replace(path)


class Store:
    """SQLite is authoritative; text exports are flushed after every work batch."""

    def __init__(self, config: Config, host: str, seeds: list[str]) -> None:
        self.host = host
        # IPv6 ':' is not a valid filename character on Windows.
        name = "ipv6_" + host.replace(":", "_") if ":" in host else host
        self.path = config.output / "domains" / f"{name}.txt"
        self.db = sqlite3.connect(config.output / "checkpoints" / f"{name}.sqlite3")
        self.db.executescript("""
            PRAGMA journal_mode=WAL;
            PRAGMA synchronous=FULL;
            CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS urls (
                url TEXT PRIMARY KEY, depth INTEGER NOT NULL, visited INTEGER NOT NULL DEFAULT 0);
            CREATE INDEX IF NOT EXISTS frontier ON urls(visited, depth);
            CREATE TABLE IF NOT EXISTS sitemaps (
                url TEXT PRIMARY KEY, state TEXT NOT NULL DEFAULT 'pending',
                kind TEXT, locations TEXT, error TEXT, required INTEGER NOT NULL DEFAULT 0);
            CREATE INDEX IF NOT EXISTS sitemap_frontier ON sitemaps(state);
        """)
        if not config.resume:
            for table in ("meta", "urls", "sitemaps"):
                self.db.execute(f"DELETE FROM {table}")
            self.db.commit()
        saved_seeds = self.get("seeds")
        if saved_seeds is not None and saved_seeds != seeds:
            self.db.close()
            raise ValueError(f"Seeds changed for {host}; use a new --output directory or omit --resume")
        self.set("seeds", seeds)
        self.set("host", host)
        self.db.commit()
        self.pending_output: list[str] = []
        self.count = self.db.execute("SELECT count(*) FROM urls").fetchone()[0]
        self.stream: Any = None

    def get(self, key: str, default: Any = None) -> Any:
        row = self.db.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        return json.loads(row[0]) if row else default

    def set(self, key: str, value: Any) -> None:
        self.db.execute("INSERT OR REPLACE INTO meta VALUES (?, ?)", (key, json.dumps(value)))

    def contains(self, url: str) -> bool:
        return self.db.execute("SELECT 1 FROM urls WHERE url=?", (url,)).fetchone() is not None

    def add(self, url: str, depth: int, visited: bool = False) -> bool:
        cursor = self.db.execute("INSERT OR IGNORE INTO urls VALUES (?, ?, ?)", (url, depth, int(visited)))
        if cursor.rowcount:
            self.count += 1
            self.pending_output.append(url)
            return True
        return False

    def flush(self, aggregate: Any = None) -> None:
        self.db.commit()
        if self.stream is not None:
            for url in self.pending_output:
                self.stream.write(url + "\n")
                aggregate.write(url + "\n")
            self.stream.flush()
            aggregate.flush()
        self.pending_output.clear()

    def export(self, aggregate: Any) -> None:
        # Rebuild from committed rows on resume, repairing any interrupted append.
        with self.path.open("w", encoding="utf-8", newline="\n") as stream:
            for (url,) in self.db.execute("SELECT url FROM urls ORDER BY rowid"):
                stream.write(url + "\n")
                aggregate.write(url + "\n")
        self.stream = self.path.open("a", encoding="utf-8", newline="\n")

    def close(self) -> None:
        if self.stream is not None:
            self.stream.close()
        self.db.close()


@dataclass
class Response:
    url: str
    status: int = 0
    body: bytes = b""
    content_type: str = ""
    charset: str = "utf-8"
    error: str | None = None

    def text(self) -> str:
        try:
            return self.body.decode(self.charset, errors="replace")
        except LookupError:
            return self.body.decode("utf-8", errors="replace")


@dataclass
class Policy:
    parser: RobotFileParser = field(default_factory=RobotFileParser)
    mode: str = "deny"
    reason: str = "robots.txt not checked"
    sitemaps: list[str] = field(default_factory=list)


class DomainHTTP:
    """Manual redirects enforce scope/robots *before* every outgoing request."""

    def __init__(self, session: aiohttp.ClientSession, config: Config, store: Store) -> None:
        self.session, self.config, self.store = session, config, store
        self.host = store.host
        self.policies: dict[str, Policy] = {}
        self.policy_locks: dict[str, asyncio.Lock] = {}
        self.sem = asyncio.Semaphore(config.per_domain)
        self.rate_lock = asyncio.Lock()
        self.next_request = 0.0
        self.delay = 1 / config.rate_limit
        self.metrics: Counter[str] = Counter(store.get("metrics", {}))

    def note_error(self, message: str) -> None:
        self.metrics["errors"] += 1
        LOG.warning("[%s] %s", self.host, message)

    async def throttle(self) -> None:
        async with self.rate_lock:
            while self.next_request > time.monotonic():
                await asyncio.sleep(self.next_request - time.monotonic())
            self.next_request = time.monotonic() + self.delay

    async def once(self, url: str, html_only: bool = False) -> tuple[Response, str | None, str | None]:
        async with self.sem:
            await self.throttle()
            self.metrics["requests"] += 1
            async with self.session.get(url, allow_redirects=False) as reply:
                self.metrics[f"http_{reply.status}"] += 1
                result = Response(url, reply.status, content_type=reply.content_type,
                                  charset=reply.charset or "utf-8")
                location = reply.headers.get("Location")
                retry_after = reply.headers.get("Retry-After")
                if 200 <= reply.status < 300:
                    if html_only and reply.content_type not in {"text/html", "application/xhtml+xml"}:
                        return result, location, retry_after
                    body = bytearray()
                    async for chunk in reply.content.iter_chunked(65536):
                        body.extend(chunk)
                        if len(body) > self.config.max_bytes:
                            result.error = "response exceeds --max-bytes"
                            break
                    if result.error is None:
                        result.body = bytes(body)
                return result, location, retry_after

    def retry_delay(self, attempt: int, header: str | None) -> float:
        delay = self.config.backoff * 2 ** attempt
        if header:
            try:
                delay = max(delay, float(header))
            except ValueError:
                try:
                    when = parsedate_to_datetime(header)
                    delay = max(delay, when.timestamp() - time.time())
                except (ValueError, TypeError, OverflowError):
                    pass
        return max(0, delay)

    async def fetch(self, url: str, *, robots: bool = False, html_only: bool = False) -> Response:
        current = normalize_url(url, host=self.host)
        if current is None:
            return Response(url, error="out_of_scope")
        seen: set[str] = set()
        for _ in range(11):
            if current in seen:
                self.note_error(f"Redirect loop: {url}")
                return Response(current, error="redirect_loop")
            seen.add(current)
            if not robots and not await self.allowed(current):
                self.metrics["robots_blocked"] += 1
                return Response(current, error="robots_disallowed")
            for attempt in range(self.config.retries + 1):
                header = None
                location = None
                try:
                    result, location, header = await self.once(current, html_only)
                except (aiohttp.ClientError, asyncio.TimeoutError, OSError) as exc:
                    result = Response(current, error=f"{type(exc).__name__}: {exc}")
                retry = result.status in {408, 429, 500, 502, 503, 504} or (result.status == 0 and result.error is not None)
                delay = self.retry_delay(attempt, header) if retry else 0
                if retry:
                    # Apply server cooldown even when this request has exhausted its retries.
                    self.next_request = max(self.next_request, time.monotonic() + delay)
                if retry and attempt < self.config.retries:
                    self.metrics["retries"] += 1
                    # A Retry-After pauses all workers for this host, not just this request.
                    await asyncio.sleep(delay)
                    continue
                break
            if result.status in {301, 302, 303, 307, 308}:
                target = normalize_url(location or "", current, self.host)
                if target is None:
                    self.metrics["external_redirects"] += 1
                    self.note_error(f"Blocked redirect outside exact host: {current} -> {location}")
                    return Response(current, result.status, error="out_of_scope_redirect")
                current = target
                continue
            if result.error or not 200 <= result.status < 300:
                result.error = result.error or f"HTTP {result.status}"
                self.note_error(f"{current}: {result.error}")
            return result
        self.note_error(f"Too many redirects: {url}")
        return Response(current, error="too_many_redirects")

    async def policy(self, url: str) -> Policy:
        parts = urlsplit(url)
        origin = urlunsplit((parts.scheme, parts.netloc, "", "", ""))
        lock = self.policy_locks.setdefault(origin, asyncio.Lock())
        async with lock:
            if origin not in self.policies:
                self.policies[origin] = await self.load_policy(origin)
            return self.policies[origin]

    async def load_policy(self, origin: str) -> Policy:
        policy = Policy()
        result = await self.fetch(origin + "/robots.txt", robots=True)
        if result.error is None:
            text = result.text()
            if re.search(r"<\s*(?:!doctype\s+html|html)\b", text, re.I):
                policy.reason = "robots.txt returned HTML; deny until next run"
            else:
                policy.parser.parse(text.splitlines())
                policy.mode, policy.reason = "rules", "robots.txt parsed"
                for line in text.splitlines():
                    match = re.match(r"\s*sitemap\s*:\s*(\S+)", line, re.I)
                    if match:
                        candidate = normalize_url(match[1], result.url, self.host)
                        if candidate and candidate not in policy.sitemaps:
                            policy.sitemaps.append(candidate)
                delay = policy.parser.crawl_delay(self.config.user_agent)
                rate = policy.parser.request_rate(self.config.user_agent)
                if delay is not None:
                    self.delay = max(self.delay, float(delay))
                if rate and rate.requests > 0:
                    self.delay = max(self.delay, rate.seconds / rate.requests)
                self.next_request = max(self.next_request, time.monotonic() + self.delay)
        elif result.status in {404, 410}:
            policy.mode, policy.reason = "allow", f"robots.txt HTTP {result.status}"
        else:
            policy.reason = f"robots.txt unavailable ({result.error}); deny until next run"
        LOG.info("[%s] %s: %s", self.host, origin, policy.reason)
        return policy

    async def allowed(self, url: str) -> bool:
        policy = await self.policy(url)
        return policy.mode == "allow" or (policy.mode == "rules" and policy.parser.can_fetch(self.config.user_agent, url))


def parse_sitemap(body: bytes, max_bytes: int) -> tuple[str, list[str]]:
    if body.startswith(b"\x1f\x8b"):
        with gzip.GzipFile(fileobj=io.BytesIO(body)) as stream:
            body = stream.read(max_bytes + 1)
    if len(body) > max_bytes:
        raise ValueError("decompressed sitemap exceeds --max-bytes")
    root = SafeET.fromstring(body, forbid_dtd=True)
    kind = root.tag.split("}")[-1]
    namespace = root.tag[1:].split("}")[0] if root.tag.startswith("{") else ""
    if kind not in {"urlset", "sitemapindex"} or namespace not in {"", SITEMAP_NS}:
        raise ValueError("XML root is not a sitemap urlset/sitemapindex")
    prefix = f"{{{namespace}}}" if namespace else ""
    item_tag = prefix + ("url" if kind == "urlset" else "sitemap")
    locations: list[str] = []
    for item in root:
        if item.tag != item_tag:
            raise ValueError("unexpected element in sitemap")
        locs = item.findall(prefix + "loc")
        if len(locs) != 1 or not (locs[0].text or "").strip():
            raise ValueError("sitemap entry must contain exactly one nonempty loc")
        locations.append((locs[0].text or "").strip())
    return kind, locations


class Links(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.hrefs: list[str] = []
        self.base: str | None = None

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = dict(attrs)
        if tag == "base" and self.base is None and values.get("href"):
            self.base = values["href"]
        if tag in {"a", "area"} and values.get("href"):
            self.hrefs.append(values["href"] or "")


class TrapGuard:
    def __init__(self, config: Config, store: Store) -> None:
        self.config = config
        self.variants: Counter[tuple[str, tuple[str, ...]]] = Counter()
        self.calendars: Counter[str] = Counter()
        for (url,) in store.db.execute("SELECT url FROM urls"):
            self.record(url)

    @staticmethod
    def keys(url: str) -> tuple[tuple[str, tuple[str, ...]], str | None]:
        parts = urlsplit(url)
        params = parse_qsl(parts.query, keep_blank_values=True)
        path = unquote(parts.path)
        family = re.sub(r"(?<!\d)(?:19|20|21)\d{2}[-/]\d{1,2}(?:[-/]\d{1,2})?(?!\d)", "{date}", path)
        calendar = family if family != path or any(re.search(r"date|month|year|calendar", k, re.I) for k, _ in params) else None
        return (path, tuple(sorted(k.lower() for k, _ in params))), calendar

    def reason(self, url: str) -> str | None:
        c = self.config
        if len(url) > c.max_url_length:
            return "url_length"
        parts = urlsplit(url)
        segments = [s for s in unquote(parts.path).split("/") if s]
        if c.path_repeats and segments and max(Counter(segments).values()) > c.path_repeats:
            return "repeated_path"
        for key, value in parse_qsl(parts.query, keep_blank_values=True):
            if c.max_page and key.lower() in {"page", "paged", "pageno", "page_no", "pagenum", "offset", "start"}:
                if value.isdigit() and int(value) > c.max_page:
                    return "pagination"
        variant, calendar = self.keys(url)
        if c.query_variants and parts.query and self.variants[variant] >= c.query_variants:
            return "query_variants"
        if c.calendar_variants and calendar and self.calendars[calendar] >= c.calendar_variants:
            return "calendar_variants"
        return None

    def record(self, url: str) -> None:
        variant, calendar = self.keys(url)
        self.variants[variant] += 1
        if calendar:
            self.calendars[calendar] += 1


class DomainCrawler:
    def __init__(self, config: Config, store: Store, http: DomainHTTP, seeds: list[str]) -> None:
        self.config, self.store, self.http, self.seeds = config, store, http, seeds
        self.host = store.host
        self.guard: TrapGuard | None = None

    def checkpoint(self, aggregate: Any = None) -> None:
        self.store.set("metrics", dict(self.http.metrics))
        self.store.flush(aggregate)

    async def probe(self) -> dict[str, Any]:
        """Cache validated sitemap trees; no page crawl or URL extraction here."""
        store = self.store
        for seed in self.seeds:
            await self.http.policy(seed)
        pending = store.db.execute("SELECT count(*) FROM sitemaps WHERE state='pending'").fetchone()[0]
        processed = store.db.execute("SELECT count(*) FROM sitemaps WHERE state!='pending'").fetchone()[0]
        can_continue = pending and (not self.config.max_sitemaps or processed < self.config.max_sitemaps)
        if store.get("probe_done", False) and not can_continue:
            return self.report()
        store.set("sitemap_limit", False)
        for seed in self.seeds:
            policy = await self.http.policy(seed)
            parts = urlsplit(seed)
            origin = urlunsplit((parts.scheme, parts.netloc, "/", "", ""))
            candidates = policy.sitemaps + [urljoin(origin, p) for p in ("sitemap.xml", "sitemap_index.xml", "sitemap.xml.gz")]
            for candidate in candidates:
                store.db.execute("INSERT INTO sitemaps(url, required) VALUES (?, ?) "
                                 "ON CONFLICT(url) DO UPDATE SET required=max(required, excluded.required)",
                                 (candidate, int(candidate in policy.sitemaps)))
        self.checkpoint()
        while True:
            row = store.db.execute("SELECT url FROM sitemaps WHERE state='pending' ORDER BY rowid LIMIT 1").fetchone()
            if row is None:
                break
            processed = store.db.execute("SELECT count(*) FROM sitemaps WHERE state!='pending'").fetchone()[0]
            if self.config.max_sitemaps and processed >= self.config.max_sitemaps:
                store.set("sitemap_limit", True)
                break
            url = row[0]
            reply = await self.http.fetch(url)
            error = reply.error
            kind: str | None = None
            locations: list[str] = []
            if error is None:
                try:
                    kind, locations = parse_sitemap(reply.body, self.config.max_bytes)
                except (ValueError, OSError, EOFError, LookupError, zlib.error, ParseError, DefusedXmlException) as exc:
                    error = f"invalid_sitemap: {exc}"
                    self.http.note_error(f"{url}: {error}")
            store.db.execute("UPDATE sitemaps SET state=?, kind=?, locations=?, error=? WHERE url=?",
                             ("error" if error else "valid", kind, json.dumps(locations), error, url))
            if kind == "sitemapindex" and error is None:
                for loc in locations:
                    child = normalize_url(loc, reply.url, self.host)
                    if child:
                        store.db.execute("INSERT INTO sitemaps(url, required) VALUES (?, 1) "
                                         "ON CONFLICT(url) DO UPDATE SET required=1", (child,))
            # Resolve relative locs against the final same-host response URL.
            if error is None:
                store.db.execute("UPDATE sitemaps SET locations=? WHERE url=?",
                                 (json.dumps([urljoin(reply.url, loc) for loc in locations]), url))
            self.checkpoint()
        store.set("probe_done", True)
        store.set("method", "sitemap" if self.report()["valid_sitemaps"] else "bfs")
        self.checkpoint()
        report = self.report()
        LOG.info("[%s] Group %s: %s valid sitemaps", self.host, report["group"], report["valid_sitemaps"])
        return report

    def report(self) -> dict[str, Any]:
        rows = list(self.store.db.execute("SELECT url, state, kind, error FROM sitemaps ORDER BY rowid"))
        valid = sum(row[1] == "valid" for row in rows)
        return {
            "group": "A" if valid else "B", "seeds": self.seeds,
            "valid_sitemaps": valid, "sitemap_limit_reached": self.store.get("sitemap_limit", False),
            "robots": {origin: {"mode": p.mode, "reason": p.reason, "sitemaps": p.sitemaps}
                       for origin, p in self.http.policies.items()},
            "sitemaps": [{"url": u, "state": s, "kind": k, "error": e} for u, s, k, e in rows],
        }

    def at_limit(self) -> bool:
        return self.config.max_urls is not None and self.store.count >= self.config.max_urls

    async def admit(self, url: str, depth: int, *, traps: bool) -> str:
        if self.store.contains(url):
            return "duplicate"
        if self.at_limit():
            return "limit"
        if not await self.http.allowed(url):
            self.http.metrics["robots_blocked"] += 1
            return "blocked"
        if traps and self.guard:
            reason = self.guard.reason(url)
            if reason:
                self.http.metrics[f"trap_{reason}"] += 1
                return "trap"
        if self.store.add(url, depth, visited=is_static(url) or not traps):
            if self.guard:
                self.guard.record(url)
        return "added"

    async def sitemap_crawl(self, aggregate: Any) -> str:
        # Cursor position is durable: hitting a URL cap does not lose remaining locs.
        cursor = self.store.get("sitemap_cursor", [0, 0])
        for rowid, url, locations in self.store.db.execute(
                "SELECT rowid, url, locations FROM sitemaps WHERE state='valid' AND kind='urlset' AND rowid>=? ORDER BY rowid", (cursor[0],)):
            locs = json.loads(locations)
            start = cursor[1] if rowid == cursor[0] else 0
            for index in range(start, len(locs)):
                candidate = normalize_url(locs[index], url, self.host)
                if candidate and await self.admit(candidate, 0, traps=False) == "limit":
                    self.store.set("sitemap_cursor", [rowid, index])
                    self.checkpoint(aggregate)
                    return "limited"
                self.store.set("sitemap_cursor", [rowid, index + 1])
                if index % 100 == 0:
                    self.checkpoint(aggregate)
                    await asyncio.sleep(0)
            self.checkpoint(aggregate)
        return "partial" if self.report()["sitemap_limit_reached"] or any(
            row[0] == "error" for row in self.store.db.execute("SELECT state FROM sitemaps WHERE required=1")
        ) else "completed"

    async def bfs(self, aggregate: Any) -> str:
        self.guard = TrapGuard(self.config, self.store)
        for seed in self.seeds:
            if await self.admit(seed, 0, traps=True) == "limit":
                self.checkpoint(aggregate)
                return "limited"
        self.checkpoint(aggregate)
        while True:
            row = self.store.db.execute("SELECT min(depth) FROM urls WHERE visited=0").fetchone()
            depth = row[0]
            if depth is None:
                return "partial" if self.http.metrics["page_errors"] else "completed"
            if self.at_limit() or (self.config.max_depth is not None and depth >= self.config.max_depth):
                return "limited"
            batch = self.store.db.execute(
                "SELECT url FROM urls WHERE visited=0 AND depth=? ORDER BY rowid LIMIT ?",
                (depth, self.config.per_domain)).fetchall()
            replies = await asyncio.gather(*(self.http.fetch(row[0], html_only=True) for row in batch))
            limited = False
            for (url,), reply in zip(batch, replies):
                page_limited = False
                if reply.error:
                    self.http.metrics["page_errors"] += 1
                else:
                    if reply.url != url:
                        if await self.admit(reply.url, depth, traps=True) == "limit":
                            page_limited = True
                    if reply.content_type in {"text/html", "application/xhtml+xml"}:
                        parser = Links()
                        parser.feed(reply.text())
                        # An external <base> makes relative links external too.
                        base = urljoin(reply.url, parser.base) if parser.base else reply.url
                        for href in parser.hrefs:
                            candidate = normalize_url(href, base, self.host)
                            if candidate and await self.admit(candidate, depth + 1, traps=True) == "limit":
                                page_limited = True
                                break
                # Leave a capped source pending so raising the cap can rediscover its links.
                if not page_limited:
                    self.store.db.execute("UPDATE urls SET visited=1 WHERE url=?", (url,))
                    if reply.error is None and self.store.contains(reply.url):
                        self.store.db.execute("UPDATE urls SET visited=1 WHERE url=?", (reply.url,))
                limited = limited or page_limited
            self.checkpoint(aggregate)
            if limited:
                return "limited"
            await asyncio.sleep(0)

    async def crawl(self, aggregate: Any) -> dict[str, Any]:
        started = time.monotonic()
        previous_seconds = self.store.get("elapsed_seconds", 0)
        status = "interrupted"
        self.store.set("status", "running")
        self.checkpoint(aggregate)
        try:
            method = self.store.get("method", "bfs")
            LOG.info("[%s] Starting %s", self.host, method)
            status = await (self.sitemap_crawl(aggregate) if method == "sitemap" else self.bfs(aggregate))
            if self.store.count == 0 and self.http.metrics["robots_blocked"]:
                status = "blocked"
            elif self.store.count == 0 and method == "bfs":
                status = "failed"
        except asyncio.CancelledError:
            raise
        except Exception:
            status = "failed"
            self.http.note_error("Domain failed; see traceback")
            LOG.exception("[%s] Domain failed", self.host)
        finally:
            self.store.set("status", status)
            self.store.set("elapsed_seconds", previous_seconds + time.monotonic() - started)
            self.store.set("updated_at", utc_now())
            self.checkpoint(aggregate)
        LOG.info("[%s] %s: %s URLs", self.host, status, self.store.count)
        return self.summary()

    def summary(self) -> dict[str, Any]:
        return {
            "method": self.store.get("method"), "url_count": self.store.count,
            "visited": self.store.db.execute("SELECT count(*) FROM urls WHERE visited=1").fetchone()[0],
            "pending": self.store.db.execute("SELECT count(*) FROM urls WHERE visited=0").fetchone()[0],
            "elapsed_seconds": round(self.store.get("elapsed_seconds", 0), 3),
            "errors": self.http.metrics["errors"], "metrics": dict(self.http.metrics),
            "status": self.store.get("status", "pending"), "updated_at": self.store.get("updated_at"),
        }


async def run(config: Config) -> None:
    seeds = read_seeds(config.seeds)
    config.output.mkdir(parents=True, exist_ok=True)
    for name in ("domains", "checkpoints"):
        (config.output / name).mkdir(exist_ok=True)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s",
                        handlers=[logging.StreamHandler(), logging.FileHandler(config.output / "crawl.log", encoding="utf-8")], force=True)
    LOG.info("Loaded %s exact hosts; phase 1: sitemap discovery", len(seeds))
    stores: list[Store] = []
    crawlers: list[DomainCrawler] = []
    reports: dict[str, Any] = {}
    started = utc_now()
    summary_path = config.output / "crawl_summary.json"

    def save_summary() -> None:
        write_json(summary_path, {"started_at": started, "updated_at": utc_now(),
                                 "total_urls": sum(s.count for s in stores),
                                 "domains": {c.host: c.summary() for c in crawlers}})

    connector = aiohttp.TCPConnector(limit=config.concurrency * config.per_domain,
                                     limit_per_host=config.per_domain)
    try:
        async with aiohttp.ClientSession(connector=connector, timeout=aiohttp.ClientTimeout(total=config.timeout),
                                         headers={"User-Agent": config.user_agent},
                                         cookie_jar=aiohttp.DummyCookieJar()) as session:
            # Serialize discovery as requested; phase 2 begins only after every host.
            for host, host_seeds in seeds.items():
                store = Store(config, host, host_seeds)
                stores.append(store)
                crawler = DomainCrawler(config, store, DomainHTTP(session, config, store), host_seeds)
                crawlers.append(crawler)
                try:
                    reports[host] = await crawler.probe()
                    store.set("report", reports[host])
                    crawler.checkpoint()
                except asyncio.CancelledError:
                    raise
                except Exception:
                    LOG.exception("[%s] Sitemap discovery failed", host)
                    crawler.http.note_error("Sitemap discovery failed")
                    reports[host] = crawler.report()
                    store.set("method", "sitemap" if reports[host]["valid_sitemaps"] else "bfs")
                    crawler.checkpoint()
                write_json(config.output / "sitemap_report.json", {"updated_at": utc_now(), "domains": reports})
                save_summary()
            LOG.info("Phase 1 complete: %s A / %s B; phase 2: URL collection",
                     sum(r["group"] == "A" for r in reports.values()), sum(r["group"] == "B" for r in reports.values()))
            with (config.output / "all_urls.txt").open("w", encoding="utf-8", newline="\n") as aggregate:
                for store in stores:
                    store.export(aggregate)
                aggregate.flush()
                semaphore = asyncio.Semaphore(config.concurrency)

                async def worker(crawler: DomainCrawler) -> None:
                    async with semaphore:
                        await crawler.crawl(aggregate)
                        save_summary()

                tasks = [asyncio.create_task(worker(crawler)) for crawler in crawlers]
                try:
                    await asyncio.gather(*tasks)
                finally:
                    for task in tasks:
                        if not task.done():
                            task.cancel()
                    await asyncio.gather(*tasks, return_exceptions=True)
                    save_summary()
    finally:
        for store in stores:
            store.close()
    LOG.info("Finished: %s URLs. Output: %s", sum(s.count for s in stores), config.output.resolve())


def arguments(argv: list[str] | None = None) -> Config:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.ArgumentDefaultsHelpFormatter)
    parser.add_argument("--seeds", type=Path, default=Path("seed_url.txt"), help="UTF-8 seed file")
    parser.add_argument("--output", type=Path, default=Path("output"), help="Results and checkpoint directory")
    parser.add_argument("--concurrency", type=int, default=5, help="Parallel domains in phase 2")
    parser.add_argument("--per-domain", type=int, default=2, help="Concurrent requests per exact host")
    parser.add_argument("--timeout", type=float, default=20, help="Total timeout per request in seconds")
    parser.add_argument("--retries", type=int, default=2, help="Retries after the first attempt")
    parser.add_argument("--backoff", type=float, default=1, help="Initial exponential retry delay in seconds")
    parser.add_argument("--rate-limit", type=float, default=1, help="Maximum request starts per second per host")
    parser.add_argument("--max-depth", type=int, default=None, help="Maximum BFS link depth; omitted = unlimited")
    parser.add_argument("--max-urls", type=int, default=None, help="Maximum collected URLs per host; omitted = unlimited")
    parser.add_argument("--query-variants", type=int, default=100, help="BFS variants per path/query-key set; 0 disables")
    parser.add_argument("--max-page", type=int, default=1000, help="BFS page/offset value limit; 0 disables")
    parser.add_argument("--calendar-variants", type=int, default=120, help="BFS calendar variants per family; 0 disables")
    parser.add_argument("--path-repeats", type=int, default=3, help="BFS repeated path segment limit; 0 disables")
    parser.add_argument("--max-sitemaps", type=int, default=10000, help="Sitemap document safety limit per host; 0 disables")
    parser.add_argument("--max-bytes", type=int, default=20 * 1024 * 1024, help="Maximum response/decompressed sitemap bytes")
    parser.add_argument("--max-url-length", type=int, default=4096, help="BFS URL length limit")
    parser.add_argument("--user-agent", default="ExactHostCrawler/1.0", help="HTTP and robots user agent")
    parser.add_argument("--resume", action="store_true", help="Reuse checkpoints; otherwise start a fresh run in this output directory")
    args = parser.parse_args(argv)
    for name in ("timeout", "backoff", "rate_limit"):
        if not math.isfinite(getattr(args, name)):
            parser.error(f"--{name.replace('_', '-')} must be finite")
    for name in ("concurrency", "per_domain", "timeout", "rate_limit", "max_bytes", "max_url_length"):
        if getattr(args, name) <= 0:
            parser.error(f"--{name.replace('_', '-')} must be positive")
    for name in ("retries", "backoff", "query_variants", "max_page", "calendar_variants", "path_repeats", "max_sitemaps", "max_depth"):
        if getattr(args, name) is not None and getattr(args, name) < 0:
            parser.error(f"--{name.replace('_', '-')} must be nonnegative")
    if args.max_urls is not None and args.max_urls <= 0:
        parser.error("--max-urls must be positive")
    if not args.user_agent.strip() or any(c in args.user_agent for c in "\r\n"):
        parser.error("--user-agent must be a nonempty single line")
    return Config(**vars(args))


def main() -> int:
    config = arguments()
    try:
        asyncio.run(run(config))
    except KeyboardInterrupt:
        LOG.info("Stopped. Run again with --resume and the same --output to continue.")
        return 130
    except (OSError, ValueError, sqlite3.Error) as exc:
        LOG.error("%s", exc)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
