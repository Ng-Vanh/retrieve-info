from __future__ import annotations
from dataclasses import dataclass, field, asdict
import math
from pathlib import Path
import re
import tomllib


@dataclass
class DomainConfig:
    timeout: float = 25
    delay: float = 2
    concurrency: int = 1
    retry_interval: float = 15
    retry_max: float = 3600
    cooldown: float = 120
    cooldown_threshold: int = 2
    max_delay: float = 120
    method: str = 'http'
    extractor: str = 'auto'
    browser_fallback: bool = False
    min_chars: int = 80
    selectors: list[str] | None = None
    browser_wait_selector: str = 'main,article,[role="main"],#bodytext,.entry-content,.post-content'
    browser_wait_ms: int = 1000
    rate_group: str | None = None  # hosts with the same value share one rate limit (same server/IP)

    def __post_init__(self):
        for name in ('timeout','delay','concurrency','retry_interval','retry_max','cooldown','cooldown_threshold','max_delay','min_chars','browser_wait_ms'):
            value=getattr(self,name)
            if isinstance(value,bool) or not isinstance(value,(int,float)) or not math.isfinite(value) or value<=0:
                raise ValueError(f'{name} must be finite and positive')
        for name in ('concurrency','cooldown_threshold','min_chars','browser_wait_ms'):
            if not isinstance(getattr(self,name),int):raise ValueError(f'{name} must be an integer')
        if self.retry_max<self.retry_interval or self.max_delay<self.delay:
            raise ValueError('retry_max/max_delay cannot be smaller than their initial values')
        if self.method not in {'http','playwright'} or self.extractor not in {'auto','domain','trafilatura','readability'}:
            raise ValueError('Unknown fetch method or extractor')
        if self.selectors is not None:
            from lxml.etree import XPath
            if not isinstance(self.selectors,list) or not all(isinstance(s,str) for s in self.selectors):raise ValueError('selectors must be a list of XPath expressions')
            for s in self.selectors:XPath(s)


@dataclass
class Config:
    domains: dict[str,DomainConfig] = field(default_factory=lambda:{h:DomainConfig() for h in ('hust.edu.vn','clc.hust.edu.vn','fami.hust.edu.vn')})
    poll_interval: float = 15
    export_interval: float = 60
    export_batch: int = 50
    status_interval: float = 30
    robots_ttl: float = 3600
    max_bytes: int = 10*1024*1024
    user_agent: str = 'HustContentCrawler/1.0'
    browser_concurrency: int = 1
    browser_executable: str | None = None

    def __post_init__(self):
        if not self.domains:raise ValueError('At least one domain is required')
        for host in self.domains:
            if not re.fullmatch(r'[a-z0-9]+(?:[.-][a-z0-9]+)*',host) or '.' not in host:
                raise ValueError(f'Invalid exact hostname: {host}')
        for name in ('poll_interval','export_interval','export_batch','status_interval','robots_ttl','max_bytes','browser_concurrency'):
            val=getattr(self,name)
            if isinstance(val,bool) or not isinstance(val,(int,float)) or not math.isfinite(val) or val<=0:raise ValueError(f'{name} must be positive')
        for name in ('export_batch','max_bytes','browser_concurrency'):
            if not isinstance(getattr(self,name),int):raise ValueError(f'{name} must be an integer')
        if not self.user_agent.strip() or '\n' in self.user_agent or '\r' in self.user_agent:raise ValueError('Invalid user agent')


def load_config(path: Path | None = None) -> Config:
    if path is None:return Config()
    with path.open('rb') as f:data=tomllib.load(f)
    defaults=data.pop('defaults',{})
    domains=data.pop('domains',{})
    global_options=data.pop('crawler',{})
    if data:raise ValueError(f'Unknown configuration tables: {list(data)}')
    if not domains:raise ValueError('Config must explicitly list its exact domains')
    return Config(domains={h:DomainConfig(**(defaults|opts)) for h,opts in domains.items()},**global_options)
