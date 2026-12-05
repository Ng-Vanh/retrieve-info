from __future__ import annotations

import argparse
import asyncio
from contextlib import contextmanager
import importlib.util
import logging
from logging.handlers import RotatingFileHandler
import math
from pathlib import Path
import signal
import sqlite3
import sys

from .config import load_config
from .scheduler import Runner
from .store import Store


@contextmanager
def process_lock(output):
    """OS releases this lock on exit/SIGKILL; no stale PID lock after a crash."""
    path=output/'.crawler.lock'
    with path.open('a+b') as stream:
        try:
            if sys.platform=='win32':
                import msvcrt
                stream.seek(0);stream.write(b'0');stream.flush();stream.seek(0)
                msvcrt.locking(stream.fileno(),msvcrt.LK_NBLCK,1)
            else:
                import fcntl
                fcntl.flock(stream.fileno(),fcntl.LOCK_EX|fcntl.LOCK_NB)
        except OSError as exc:
            raise RuntimeError('Another content crawler/exporter holds this output directory') from exc
        try:yield
        finally:
            if sys.platform=='win32':
                stream.seek(0);msvcrt.locking(stream.fileno(),msvcrt.LK_UNLCK,1)
            else:fcntl.flock(stream.fileno(),fcntl.LOCK_UN)


def parser():
    p=argparse.ArgumentParser(description='Persistent website content crawler. Re-running always resumes.')
    p.add_argument('command',choices=['run','export','status'],nargs='?',default='run')
    p.add_argument('--config',type=Path,default=Path('content-crawler.toml'))
    p.add_argument('--source',type=Path,default=Path('output'),help='Upstream URL output, read only')
    p.add_argument('--output',type=Path,default=Path('output_content'))
    p.add_argument('--producer-done-file',type=Path,help='Explicit completion marker; otherwise inspect the last run in crawl.log')
    p.add_argument('--max-runtime',type=float,help='Operator-requested bounded pilot in seconds; retains checkpoint, does not mean completed')
    p.add_argument('--retry-permanent',action='store_true',help='Explicitly requeue permanent failures and recheck robots')
    p.add_argument('--reset-cooldown',action='store_true',help='Clear persisted domain cooldowns and failure counts before resuming')
    return p


async def run_with_signals(runner,max_runtime):
    loop=asyncio.get_running_loop()
    installed=[]
    for sig in (signal.SIGINT,signal.SIGTERM):
        try:
            loop.add_signal_handler(sig,runner.stop.set);installed.append(sig)
        except (NotImplementedError,RuntimeError):pass
    try:return await runner.run(max_runtime=max_runtime)
    finally:
        for sig in installed:loop.remove_signal_handler(sig)


def main(argv=None):
    args=parser().parse_args(argv)
    try:
        config=load_config(args.config)
        source,output=args.source.resolve(),args.output.resolve()
        if output==source or output.is_relative_to(source) or source.is_relative_to(output):
            raise ValueError('--source and --output must be separate, non-nested directories')
        if args.max_runtime is not None and (not math.isfinite(args.max_runtime) or args.max_runtime<=0):
            raise ValueError('--max-runtime must be positive and finite')
        if args.command=='status':
            db=sqlite3.connect((output/'content.sqlite3').as_uri()+'?mode=ro',uri=True)
            try:
                for row in db.execute('SELECT domain,status,count(*) FROM urls GROUP BY domain,status ORDER BY domain,status'):print(*row,sep='\t')
            finally:db.close()
            return 0
        if args.command=='run':
            for cfg in config.domains.values():
                for name,enabled in [('playwright',cfg.method=='playwright' or cfg.browser_fallback),('trafilatura',cfg.extractor=='trafilatura'),('readability',cfg.extractor=='readability')]:
                    if enabled and not importlib.util.find_spec(name):raise ValueError(f'Configured dependency {name} is missing; install requirements-content-optional.txt')
        output.mkdir(parents=True,exist_ok=True)
        with process_lock(output):
            logging.basicConfig(level=logging.INFO,format='%(asctime)s %(levelname)s %(name)s %(message)s',handlers=[logging.StreamHandler(),RotatingFileHandler(output/'content.log',maxBytes=10*1024*1024,backupCount=5,encoding='utf-8')],force=True)
            store=Store(output/'content.sqlite3',config.domains)
            try:
                if args.command=='export':store.export(output,config.domains);return 0
                if args.retry_permanent:
                    with store.db:
                        for host in config.domains:
                            store.db.execute("UPDATE urls SET status='PENDING',next_retry=0,not_found_count=0 WHERE domain=? AND status='FAILED_PERMANENT'",(host,))
                        store.db.execute('DELETE FROM robots')
                if args.reset_cooldown:
                    with store.db:
                        for host in config.domains:
                            store.db.execute('UPDATE domains SET cooldown_until=0,failures=0 WHERE host=?',(host,))
                runner=Runner(store,config,source,output,marker=args.producer_done_file)
                result=asyncio.run(run_with_signals(runner,args.max_runtime))
                return 0 if result=='completed' else 130 if result=='stopped' else 2
            finally:store.close()
    except KeyboardInterrupt:
        return 130
    except (ValueError,RuntimeError,OSError,sqlite3.Error) as exc:
        logging.error('%s: %s',type(exc).__name__,exc)
        return 1


if __name__=='__main__':raise SystemExit(main())
