"""Bound OS DNS lookups without unkillable getaddrinfo executor threads.

The connector caches successful results; a short-lived child only runs on cache misses.
This uses the OS resolver and trust configuration, not an external DNS service.
Contract verified against aiohttp.abc.AbstractResolver and aiohttp.resolver.ThreadedResolver.
"""
from __future__ import annotations

import asyncio
import json
import socket
import sys

from aiohttp.abc import AbstractResolver

DNS_CODE='''import json,socket,sys
try:
    result=socket.getaddrinfo(sys.argv[1],int(sys.argv[2]),family=int(sys.argv[3]),type=socket.SOCK_STREAM)
    print(json.dumps(result))
except OSError as exc:
    print(json.dumps({'error':str(exc),'errno':exc.errno}));sys.exit(2)
'''


class CancellableResolver(AbstractResolver):
    def __init__(self,timeouts):
        self.timeouts=timeouts
        self.processes=set()

    async def resolve(self,host,port=0,family=socket.AF_INET):
        process=None
        try:
            async with asyncio.timeout(self.timeouts.get(host,10)):
                process=await asyncio.create_subprocess_exec(sys.executable,'-c',DNS_CODE,host,str(port),str(int(family)),stdout=asyncio.subprocess.PIPE,stderr=asyncio.subprocess.DEVNULL)
                self.processes.add(process)
                output,_=await process.communicate()
                data=json.loads(output)
                if process.returncode or isinstance(data,dict):raise socket.gaierror(data.get('errno') or socket.EAI_AGAIN,data.get('error','DNS lookup failed'))
                results=[]
                for address_family,_,proto,_,address in data:
                    if address_family not in {socket.AF_INET,socket.AF_INET6}:continue
                    ip=address[0]
                    if address_family==socket.AF_INET6 and len(address)>3 and address[3]:ip+='%' + str(address[3])
                    results.append({'hostname':host,'host':ip,'port':address[1],'family':address_family,'proto':proto,'flags':socket.AI_NUMERICHOST|socket.AI_NUMERICSERV})
                if not results:raise OSError('DNS returned no supported addresses')
                return results
        finally:
            if process is not None:
                if process.returncode is None:
                    try:process.kill()
                    except ProcessLookupError:pass
                await process.wait()
                self.processes.discard(process)

    async def close(self):
        processes=list(self.processes)
        for process in processes:
            if process.returncode is None:
                try:process.kill()
                except ProcessLookupError:pass
        await asyncio.gather(*(p.wait() for p in processes),return_exceptions=True)
        self.processes.difference_update(processes)
