"""Bounded HTTP with shared sessions, origin-specific robots and checked redirects.

APIs: https://docs.aiohttp.org/en/stable/client_quickstart.html
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
from email.utils import parsedate_to_datetime
import logging
import re
import time
from urllib.parse import urljoin, urlsplit, urlunsplit
from urllib.robotparser import RobotFileParser

import aiohttp

from .input import validate_url
from .dns import CancellableResolver

LOG=logging.getLogger(__name__)


@dataclass
class Response:
    url: str
    status: int
    headers: dict
    body: bytes
    fetch_method: str = 'http'


class FetchProblem(Exception):
    def __init__(self, kind, message, *, status=None, retry_after=0):
        super().__init__(message)
        self.kind,self.status,self.retry_after=kind,status,retry_after


def retry_after_seconds(value, now=None):
    now=time.time() if now is None else now
    try:
        return max(0,float(int(value)))
    except (TypeError,ValueError,OverflowError):
        try:
            return max(0,parsedate_to_datetime(value).timestamp()-now)
        except (TypeError,ValueError,OverflowError,AttributeError):
            return 0


def check_status(response):
    status=response.status
    after=retry_after_seconds(response.headers.get('retry-after'))
    if status==403 and after:
        raise FetchProblem('temporary','HTTP 403 with temporary Retry-After restriction',status=status,retry_after=after)
    if status in {404,410}:
        raise FetchProblem('not_found',f'HTTP {status}; confirmation required',status=status)
    if status in {400,401,403,405,407,414,415,422,451}:
        raise FetchProblem('permanent',f'HTTP {status}: access not permitted',status=status)
    if status in {408,425,429} or 500<=status<=599:
        raise FetchProblem('temporary',f'HTTP {status}',status=status,retry_after=after)
    if not 200<=status<300:
        # Unknown HTTP failures may be transient; do not discard without evidence.
        raise FetchProblem('temporary',f'Unexpected HTTP {status}',status=status,retry_after=after)


def with_slash(url):
    """https://h/a/b -> https://h/a/b/ ; None if it already ends in / or looks like a file."""
    p=urlsplit(url)
    last=p.path.rsplit('/',1)[-1]
    if not last or '.' in last:return None
    return urlunsplit(p._replace(path=p.path+'/'))


class HttpClient:
    def __init__(self,store,config,*,transport=None,clock=time.time,sleep=asyncio.sleep):
        self.store,self.config=store,config
        self.transport=transport
        self.clock,self.sleep=clock,sleep
        self.session=None
        self.resolver=None
        # Hosts sharing a server (rate_group, e.g. its IP) share one lock and one request clock,
        # so a server hosting 10 sites still sees one request per `delay`, not ten.
        groups={c.rate_group or h for h,c in config.domains.items()}
        group_locks={g:asyncio.Lock() for g in groups}
        self.group_of={h:c.rate_group or h for h,c in config.domains.items()}
        self.locks={h:group_locks[self.group_of[h]] for h in config.domains}
        self.group_next={g:0.0 for g in groups}
        self.group_hosts={g:[h for h in config.domains if self.group_of[h]==g] for g in groups}
        self.robot_locks={}
        # Hosts seen redirecting /path -> /path/ (NukeViet, WordPress). Our URL lists lost the
        # trailing slash, so each URL cost an extra rate-limited request; add it up front instead.
        self.slash_hosts=set()

    async def raw(self,url,host):
        cfg=self.config.domains[host]
        # Count robots, retries, redirects, and browser requests in the same limiter.
        group=self.group_of[host]
        async with self.locks[host]:
            while True:
                state=self.store.domain(host)
                wait=max(state['next_request'],state['cooldown_until'],self.group_next[group])-self.clock()
                if wait<=0:break
                await self.sleep(wait)
            now=self.clock()
            spacing=max(cfg.delay,self.store.domain(host)['delay'])
            self.store.domain_update(host,next_request=now+spacing)
            # A 429 on any member slows the whole server group (its delay was raised by the scheduler).
            self.group_next[group]=now+max([spacing]+[self.store.domain(h)['delay'] for h in self.group_hosts[group]])
        try:
            if self.transport:
                return await self.transport(url,cfg)
            if self.session is None:
                self.resolver=CancellableResolver({h:c.timeout for h,c in self.config.domains.items()})
                self.session=aiohttp.ClientSession(headers={'User-Agent':self.config.user_agent},
                    cookie_jar=aiohttp.DummyCookieJar(),connector=aiohttp.TCPConnector(resolver=self.resolver,ttl_dns_cache=300,limit=sum(c.concurrency for c in self.config.domains.values())))
            async with self.session.get(url,allow_redirects=False,timeout=aiohttp.ClientTimeout(total=cfg.timeout)) as resp:
                if resp.status>=300:
                    return Response(str(resp.url),resp.status,{k.lower():v for k,v in resp.headers.items()},b'')
                if resp.content_length and resp.content_length>self.config.max_bytes:
                    raise FetchProblem('permanent','Response exceeds configured max_bytes',status=resp.status)
                chunks=[];size=0
                async for chunk in resp.content.iter_chunked(65536):
                    size+=len(chunk)
                    if size>self.config.max_bytes:
                        raise FetchProblem('permanent','Decompressed response exceeds max_bytes',status=resp.status)
                    chunks.append(chunk)
                return Response(str(resp.url),resp.status,{k.lower():v for k,v in resp.headers.items()},b''.join(chunks))
        except (aiohttp.ClientError,asyncio.TimeoutError,OSError) as exc:
            raise FetchProblem('temporary',f'{type(exc).__name__}: {exc}') from exc

    async def robots(self,url,host):
        p=urlsplit(url);origin=urlunsplit((p.scheme,p.netloc,'','',''))
        lock=self.robot_locks.setdefault(origin,asyncio.Lock())
        async with lock:
            cached=self.store.robot(origin)
            if cached and cached['expires']>self.clock():
                body,mode=cached['body'],cached['mode']
            else:
                current=origin+'/robots.txt'
                for _ in range(6):
                    reply=await self.raw(current,host)
                    if reply.status in {301,302,303,307,308}:
                        current=self.redirect_target(reply,current,host)
                        continue
                    break
                else:
                    raise FetchProblem('temporary','robots redirect loop')
                if reply.status in {404,410}:
                    body,mode='','allow'
                elif reply.status in {401,403,451} and not retry_after_seconds(reply.headers.get('retry-after')):
                    body,mode='','deny'
                else:
                    check_status(reply)
                    try:body=reply.body.decode('utf-8-sig')
                    except UnicodeDecodeError as exc:raise FetchProblem('temporary','Invalid robots encoding') from exc
                    if re.search(r'<(?:!doctype|html|head|body|script|h[1-6]|div|form)\b',body[:4096],re.I):
                        # Soft-404 page served as robots.txt (e.g. ctsv): it contains no rules, so there are
                        # none to obey; treated like a missing robots.txt, as major crawlers do.
                        LOG.warning('robots origin=%s served HTML; treating as no robots.txt',origin)
                        body,mode='','allow'
                    else:
                        directives=[line.split('#',1)[0].strip() for line in body.splitlines()]
                        if any(directives) and not any(re.match(r'(?:user-agent|allow|disallow|sitemap|crawl-delay|request-rate|host)\s*:',line,re.I) for line in directives):
                            raise FetchProblem('temporary','Unrecognized robots response, refusing to assume allow-all')
                        mode='rules'
                self.store.save_robot(origin,body,mode,self.clock()+self.config.robots_ttl)
                LOG.info('robots origin=%s mode=%s',origin,mode)
            if mode=='deny':
                raise FetchProblem('permanent','robots.txt access denied')
            if mode=='rules':
                parser=RobotFileParser();parser.parse(body.splitlines())
                ua=self.config.user_agent
                if not parser.can_fetch(ua,url):
                    raise FetchProblem('permanent','Disallowed by robots.txt')
                delay=parser.crawl_delay(ua) or 0
                rate=parser.request_rate(ua)
                if rate and rate.requests:delay=max(delay,rate.seconds/rate.requests)
                if delay>self.store.domain(host)['delay']:
                    self.store.domain_update(host,delay=delay,next_request=max(self.store.domain(host)['next_request'],self.clock()+delay))
                return delay
            return 0

    def redirect_target(self,response,current,host):
        target=urljoin(current,response.headers.get('location',''))
        normalized,new_host,error=validate_url(target,[host])
        if not normalized or error or new_host!=host or not response.headers.get('location'):
            raise FetchProblem('permanent','Redirect outside exact hostname or invalid target',status=response.status)
        return normalized

    async def fetch(self,url):
        host=urlsplit(url).hostname
        normalized,_,error=validate_url(url,self.config.domains)
        if error or not normalized:
            raise FetchProblem('permanent',error or 'invalid_url')
        current=normalized;seen=set()
        guessed=with_slash(normalized) if host in self.slash_hosts else None
        if guessed:current=guessed
        for _ in range(6):
            if current in seen:raise FetchProblem('permanent','Redirect loop')
            seen.add(current)
            await self.robots(current,host)
            reply=await self.raw(current,host)
            if reply.status in {301,302,303,307,308}:
                target=self.redirect_target(reply,current,host)
                if target==with_slash(current):
                    self.slash_hosts.add(host)
                current=target
                continue
            if guessed and current==guessed and reply.status in {404,410}:
                current=normalized;guessed=None  # this URL really has no trailing slash
                continue
            check_status(reply)
            return reply
        raise FetchProblem('permanent','Too many redirects')

    async def close(self):
        try:
            if self.session:await self.session.close()
        finally:
            if self.resolver:await self.resolver.close()
