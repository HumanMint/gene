"""Lets the audio containers, which have IPv4 only, reach YouTube over the host's IPv6. Nothing else."""
import asyncio
import logging
import os
import re
import socket
import sys
from contextlib import suppress
from ipaddress import IPv4Address, ip_address, ip_network

PORT, CONNECTIONS, HEAD_SECONDS, CONNECT_SECONDS, IDLE_SECONDS, CLOSE_SECONDS = 2336, 32, 10, 5, 60, 5
REQUEST = re.compile(rb'CONNECT ([!-~]{1,254}):443 HTTP/1\.[01]\r\n')
ALLOWED = re.compile(r'(?:[a-z0-9_-]{1,63}\.)*(?:youtube|googlevideo)\.com')
PUBLIC, SIX_TO_FOUR = ip_network('2000::/3'), ip_network('2002::/16')
REFUSED, FAILED = (b'HTTP/1.1 %s\r\nContent-Length: 0\r\nConnection: close\r\n\r\n' % status
                   for status in (b'403 Forbidden', b'502 Bad Gateway'))

def listener(address, interface):
    """Listens on this address, and only for what arrives through this interface."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_BINDTODEVICE, interface.encode() + b'\0')
    sock.bind((address, PORT))
    return sock

def is_host(address):  # Only an address of this host itself can be bound. Any surprise counts as one.
    with suppress(Exception), socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        try:
            sock.bind((address, 0))
        except OSError:
            return False
    return True

async def connect(host):
    found = await asyncio.get_running_loop().getaddrinfo(host, 443, family=socket.AF_INET6, type=socket.SOCK_STREAM)
    for address in (ip_address(row[4][0]) for row in found):
        if address in PUBLIC and address.is_global and address not in SIX_TO_FOUR:
            with suppress(OSError):  # The checked address itself: the name is not looked up again.
                return await asyncio.open_connection(str(address), 443, family=socket.AF_INET6)
    raise OSError('No usable address')

async def pump(reader, writer, idle):
    while data := await reader.read(65536):
        idle.reschedule(asyncio.get_running_loop().time() + IDLE_SECONDS)
        writer.write(data)
        await writer.drain()
    writer.write_eof()  # The other direction goes on.

async def shut(writer):
    with suppress(Exception):
        async with asyncio.timeout(CLOSE_SECONDS):
            writer.close()
            await writer.wait_closed()
    writer.transport.abort()  # Also when the other side never reads the rest.

async def serve(address, interface):
    clients = set()
    async def handle(reader, writer):
        peer, upstream, request = writer.get_extra_info('peername'), None, None
        if not peer or len(clients) >= CONNECTIONS or is_host(peer[0]):  # Only containers are served.
            return writer.transport.abort()
        clients.add(writer)
        try:
            async with asyncio.timeout(HEAD_SECONDS):
                with suppress(asyncio.LimitOverrunError):
                    request = REQUEST.match(await reader.readuntil(b'\r\n\r\n'))
            host = request[1].decode().lower().removesuffix('.') if request else ''
            if not ALLOWED.fullmatch(host):
                return writer.write(REFUSED)
            try:
                async with asyncio.timeout(CONNECT_SECONDS):
                    answers, upstream = await connect(host)
            except (OSError, UnicodeError):  # A timeout is an OSError too.
                return writer.write(FAILED)
            writer.write(b'HTTP/1.1 200 Connection established\r\n\r\n')
            async with asyncio.timeout(IDLE_SECONDS) as idle, asyncio.TaskGroup() as both:
                both.create_task(pump(reader, upstream, idle))
                both.create_task(pump(answers, writer, idle))
        except Exception:
            pass  # Nothing about a connection is logged.
        finally:
            await asyncio.gather(*(shut(one) for one in (writer, upstream) if one))
            clients.discard(writer)
    async with await asyncio.start_server(handle, sock=listener(address, interface), limit=8192) as server:
        await server.serve_forever()

def main():
    logging.disable()  # asyncio's own messages name addresses.
    setting = re.fullmatch(r'([0-9.]+)%([A-Za-z0-9_.-]{1,15})', os.getenv('GENE_SONG_PROXY_LISTEN', ''))
    try:
        if not setting or not int(IPv4Address(setting[1])):
            raise ValueError
        asyncio.run(serve(setting[1], setting[2]))
    except (ValueError, OSError):
        sys.exit('Set GENE_SONG_PROXY_LISTEN to <IPv4 address>%<interface>, both present on this host.')

if __name__ == '__main__':
    main()
