"""Optional Chromium renderer. Every GET passes through the same HTTP/robots limiter.

https://playwright.dev/python/docs/api/class-browsercontext#browser-context-route
Service workers are blocked so that routes cannot be bypassed.
"""
from __future__ import annotations

import asyncio
import html
import re
from urllib.parse import urlsplit, urljoin

from .http import FetchProblem, Response
from .extract import decode_html


def prepare_document(response, requested_url):
    source=decode_html(response.body,response.headers.get('content-type',''))
    if response.url!=requested_url:
        match=re.search(r'<base\b[^>]*href\s*=\s*([\'"])(.*?)\1',source,re.I|re.S)
        if match:
            absolute=html.escape(urljoin(response.url,html.unescape(match[2])),quote=True)
            source=source[:match.start(2)]+absolute+source[match.end(2):]
        else:
            base='<base href="'+html.escape(response.url,quote=True)+'">'
            match=re.search(r'<head\b[^>]*>',source,re.I)
            source=source[:match.end()]+base+source[match.end():] if match else base+source
    headers={k:v for k,v in response.headers.items() if k not in {'content-encoding','content-length','transfer-encoding','set-cookie','connection'}}
    headers['content-type']='text/html; charset=utf-8'
    return source.encode('utf-8'),headers


class Browser:
    def __init__(self,http,config):
        self.http,self.config=http,config
        self.semaphore=asyncio.Semaphore(config.browser_concurrency)
        self.start_lock=asyncio.Lock()
        self.playwright=None;self.browser=None

    async def start(self):
        async with self.start_lock:
            if self.browser and self.browser.is_connected():return
            try:
                from playwright.async_api import async_playwright
            except ImportError as exc:
                raise FetchProblem('temporary','Browser required: install playwright and its Chromium runtime') from exc
            if self.playwright is None:self.playwright=await async_playwright().start()
            options={'headless':True}
            if self.config.browser_executable:options['executable_path']=self.config.browser_executable
            try:
                self.browser=await self.playwright.chromium.launch(**options)
            except Exception as exc:
                raise FetchProblem('temporary',f'Unable to launch Chromium: {exc}') from exc

    async def render(self,url,initial_response=None):
        host=urlsplit(url).hostname;cfg=self.config.domains[host]
        async with self.semaphore:
            initial_response=initial_response or await self.http.fetch(url)
            if 'html' not in initial_response.headers.get('content-type','').lower():
                raise FetchProblem('permanent','Browser input is not HTML')
            await self.start()
            context=await self.browser.new_context(user_agent=self.config.user_agent,service_workers='block',accept_downloads=False)
            failures=[];main=[]
            async def route_request(route):
                request=route.request
                if urlsplit(request.url).hostname!=host or request.method!='GET' or request.resource_type in {'image','media','font','websocket'}:
                    if request.is_navigation_request():
                        failures.append(FetchProblem('permanent','Browser navigation outside allowed hostname or method'))
                    await route.abort()
                    return
                try:
                    reply=initial_response if request.is_navigation_request() and request.url==initial_response.url and not main else await self.http.fetch(request.url)
                    if request.is_navigation_request():main.append(reply)
                    # aiohttp already decoded compression; do not advertise compressed length/encoding.
                    if request.is_navigation_request():
                        body,headers=prepare_document(reply,request.url)
                    else:
                        body=reply.body
                        headers={k:v for k,v in reply.headers.items() if k not in {'content-encoding','content-length','transfer-encoding','set-cookie','connection'}}
                    await route.fulfill(status=reply.status,headers=headers,body=body)
                except FetchProblem as exc:
                    failures.append(exc)
                    await route.abort()
            try:
                await context.route('**/*',route_request)
                await context.route_web_socket('**/*',lambda route:route.close())
                page=await context.new_page()
                page.set_default_timeout(cfg.timeout*1000)
                await page.goto(initial_response.url,wait_until='domcontentloaded',timeout=cfg.timeout*1000)
                await page.wait_for_selector(cfg.browser_wait_selector,state='attached')
                await page.wait_for_timeout(cfg.browser_wait_ms)
                if failures:raise failures[0]
                body=(await page.content()).encode('utf-8')
                if len(body)>self.config.max_bytes:raise FetchProblem('permanent','Rendered HTML exceeds max_bytes')
                return Response(main[-1].url if main else url,200,{'content-type':'text/html; charset=utf-8'},body,'playwright')
            except FetchProblem:
                raise
            except Exception as exc:
                if failures:raise failures[0]
                raise FetchProblem('temporary',f'Browser rendering failed: {exc}') from exc
            finally:
                await context.close()

    async def close(self):
        if self.browser:await self.browser.close()
        if self.playwright:await self.playwright.stop()
