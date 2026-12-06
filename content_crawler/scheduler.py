"""Independent persistent domain queues; temporary errors never exhaust retries."""
from __future__ import annotations

import asyncio
import logging
from collections import Counter
from pathlib import Path
import random
import time

from .browser import Browser
from .documents import document_kind, extract_document
from .extract import ContentProblem, decode_html, extract
from .http import HttpClient, FetchProblem
from .input import ingest, producer_finished, input_caught_up

LOG=logging.getLogger(__name__)
DEAD_HOST_FAILURES=8  # consecutive connection errors on a host that never succeeded


def backoff(cfg,attempt,rng=random.uniform):
    base=min(cfg.retry_max,cfg.retry_interval*2**min(max(attempt-1,0),20))
    return min(cfg.retry_max,rng(base,base*1.25))


class Runner:
    def __init__(self,store,config,source:Path,output:Path,*,client=None,renderer=None,marker=None):
        self.store,self.config,self.source,self.output=store,config,source,output
        self.client=client or HttpClient(store,config)
        self.renderer=renderer or Browser(self.client,config)
        self.marker=marker
        self.stop=asyncio.Event()
        self.tasks={}
        self.started=time.monotonic()
        self.successes=0
        self.domain_successes=Counter()
        self.since_export=0
        self.last_import=0;self.last_status=0;self.last_export=0

    async def process(self,row):
        host,url=row['domain'],row['url'];cfg=self.config.domains[host]
        try:
            reply=await (self.renderer.render(url) if cfg.method=='playwright' else self.client.fetch(url))
            mime=reply.headers.get('content-type','').split(';')[0].strip().lower()
            kind=document_kind(mime,reply.url,reply.body)
            if kind:
                result=extract_document(reply.body,kind,reply.url,min_chars=cfg.min_chars)
                self.save(row,reply,result)
                return
            if mime not in {'text/html','application/xhtml+xml'}:
                raise FetchProblem('permanent',f'Unsupported content type: {mime or "missing"}',status=reply.status)
            source=decode_html(reply.body,reply.headers.get('content-type',''))
            try:
                result=extract(source,host,min_chars=cfg.min_chars,method=cfg.extractor,selectors=cfg.selectors)
            except ContentProblem as exc:
                if exc.kind in {'needs_rendering','low_quality'} and cfg.browser_fallback and reply.fetch_method!='playwright':
                    reply=await self.renderer.render(url,initial_response=reply)
                    result=extract(decode_html(reply.body,reply.headers.get('content-type','')),host,min_chars=cfg.min_chars,method=cfg.extractor,selectors=cfg.selectors)
                else:raise
            self.save(row,reply,result)
        except ContentProblem as exc:
            if exc.kind=='dependency':
                raise RuntimeError(str(exc)) from exc  # setup error, not a website problem
            if exc.kind in {'access_denied','unsupported','invalid_document','no_text'}:
                await self.failed(row,FetchProblem('permanent',str(exc)))
            elif exc.kind=='not_found':
                await self.failed(row,FetchProblem('not_found',str(exc),status=404))
            elif exc.kind=='temporary':
                await self.failed(row,FetchProblem('temporary',f'quality:{exc.kind}: {exc}'))
            else:
                await self.failed(row,FetchProblem('quality',f'quality:{exc.kind}: {exc}'))
        except FetchProblem as exc:
            await self.failed(row,exc)
        except asyncio.CancelledError:
            self.store.retry(url,'Interrupted while processing',time.time())
            raise
        # Unexpected exceptions deliberately propagate: code/storage errors must not be
        # mistaken for a website outage and retried forever. Startup recovers PROCESSING.

    def save(self,row,reply,result):
        host,url=row['domain'],row['url'];cfg=self.config.domains[host]
        self.store.success(url,result.text,title=result.title,method=result.method,fetch_method=reply.fetch_method,final_url=reply.url,quality=result.quality)
        state=self.store.domain(host)
        self.store.domain_update(host,failures=0,delay=max(cfg.delay,state['delay']*0.95))
        self.successes+=1;self.since_export+=1
        self.domain_successes[host]+=1
        LOG.info('SUCCESS domain=%s url=%s chars=%s method=%s/%s attempts=%s',host,url,len(result.text),reply.fetch_method,result.method,row['attempts'])

    async def failed(self,row,problem):
        host,url=row['domain'],row['url'];cfg=self.config.domains[host];now=time.time()
        # Retry caps: a page that still needs JS / has no text after 3 tries, or a host that still
        # cannot be reached (DNS, TLS, timeout) after 6, will not recover within a crawl; retrying
        # forever also keeps the run from ever completing. 429/5xx are not capped (server asked to wait).
        capped=(problem.kind=='quality' and row['attempts']>=3) or (
            problem.kind=='temporary' and problem.status is None and row['attempts']>=6)
        if capped:
            problem=FetchProblem('permanent',f'gave up after {row["attempts"]} attempts: {problem}',status=problem.status)
        if problem.kind=='permanent' or (problem.kind=='not_found' and row['not_found_count']>=1):
            self.store.permanent(url,str(problem),status=problem.status)
            LOG.warning('FAILED_PERMANENT domain=%s url=%s reason=%s',host,url,problem)
            return
        wait=max(backoff(cfg,row['attempts']),problem.retry_after)
        self.store.retry(url,str(problem),now+wait,status=problem.status,not_found=problem.kind=='not_found')
        if problem.kind not in {'not_found','quality'}:
            state=self.store.domain(host);failures=state['failures']+1
            updates={'failures':failures}
            if failures>=cfg.cooldown_threshold or problem.status==429 or problem.retry_after:
                cooldown=max(cfg.cooldown,wait,problem.retry_after)
                updates['cooldown_until']=max(state['cooldown_until'],now+cooldown)
            if problem.status==429 or problem.retry_after:
                updates['delay']=min(cfg.max_delay,max(cfg.delay,state['delay'])*2)
            self.store.domain_update(host,**updates)
            # Dead host: never answered (no DNS record / always times out). Per-URL retry caps would
            # still cost days on such a host (cooldown between every attempt), so give up on all of it.
            if problem.status is None and failures>=DEAD_HOST_FAILURES and self.store.counts(host)['SUCCESS']==0:
                dropped=self.store.fail_host(host,f'host unreachable: {failures} consecutive connection errors, no success')
                LOG.warning('DEAD_HOST domain=%s dropped=%s reason=%s',host,dropped,problem)
                return
        LOG.warning('RETRY domain=%s url=%s attempts=%s wait=%.2fs reason=%s',host,url,row['attempts'],wait,problem)

    def status(self):
        elapsed=max(time.monotonic()-self.started,0.001)
        totals={'total':0,**{s:0 for s in ('SUCCESS','PENDING','PROCESSING','RETRY','FAILED_PERMANENT')}}
        for host,cfg in self.config.domains.items():
            counts=self.store.counts(host);state=self.store.domain(host)
            cooldown=max(0,state['cooldown_until']-time.time())
            progress=100*(counts['SUCCESS']+counts['FAILED_PERMANENT'])/max(counts['total'],1)
            activity='COOLDOWN' if cooldown else 'RUNNING' if counts['PENDING']+counts['PROCESSING']+counts['RETRY'] else 'WAITING_FOR_INPUT'
            LOG.info('STATUS domain=%s total=%s success=%s pending=%s processing=%s retry=%s '
                     'permanent=%s completion=%.2f%% success_rate=%.2f%% state=%s cooldown=%.1fs '
                     'method=%s/%s delay=%.2fs speed=%.3f_success/s',host,counts['total'],counts['SUCCESS'],
                     counts['PENDING'],counts['PROCESSING'],counts['RETRY'],counts['FAILED_PERMANENT'],
                     progress,100*counts['SUCCESS']/max(counts['total'],1),activity,cooldown,
                     cfg.method,cfg.extractor,max(cfg.delay,state['delay']),self.domain_successes[host]/elapsed)
            for key in totals:totals[key]+=counts[key]
        LOG.info('TOTAL %s elapsed=%.1fs session_speed=%.3f_success/s',totals,elapsed,self.successes/elapsed)
        return totals

    async def run(self,*,max_runtime=None):
        deadline=time.monotonic()+max_runtime if max_runtime else None
        reason='stopped'
        try:
            while not self.stop.is_set():
                now=time.time()
                if deadline and time.monotonic()>=deadline:
                    reason='time_limit';break
                if now-self.last_import>=self.config.poll_interval:
                    added=ingest(self.store,self.source,self.config.domains)
                    if added:LOG.info('INPUT added=%s',added)
                    self.last_import=now
                for task,host in list(self.tasks.items()):
                    if task.done():
                        del self.tasks[task]
                        task.result()
                for host,cfg in self.config.domains.items():
                    state=self.store.domain(host)
                    if state['cooldown_until']>now:continue
                    active=sum(h==host for h in self.tasks.values())
                    for _ in range(max(0,cfg.concurrency-active)):
                        row=self.store.claim(host,now)
                        if row is None:break
                        task=asyncio.create_task(self.process(row));self.tasks[task]=host
                if self.since_export>=self.config.export_batch or now-self.last_export>=self.config.export_interval:
                    self.store.export(self.output)
                    self.since_export=0;self.last_export=now
                if now-self.last_status>=self.config.status_interval:
                    self.status();self.last_status=now
                if not self.tasks and not self.store.unfinished(self.config.domains) and producer_finished(self.source,self.marker):
                    # Final import after producer completion, closing the append/termination race.
                    added=ingest(self.store,self.source,self.config.domains)
                    if not added and not self.store.unfinished(self.config.domains) and input_caught_up(self.store,self.source,self.config.domains):
                        reason='completed';break
                wait=min(self.config.poll_interval,1.0)
                if deadline:wait=min(wait,max(0,deadline-time.monotonic()))
                # Sleep when idle/cooling down; event permits immediate cooperative shutdown.
                stopper=asyncio.create_task(self.stop.wait())
                try:
                    await asyncio.wait([stopper,*self.tasks],timeout=wait,return_when=asyncio.FIRST_COMPLETED)
                finally:
                    stopper.cancel();await asyncio.gather(stopper,return_exceptions=True)
        finally:
            for task in self.tasks:task.cancel()
            await asyncio.gather(*self.tasks,return_exceptions=True)
            self.tasks.clear()
            try:
                self.store.export(self.output)
                self.status()
            finally:
                try:await self.renderer.close()
                finally:await self.client.close()
        LOG.info('STOP reason=%s; checkpoint retained',reason)
        return reason
