import asyncio
import socket
import struct
import subprocess
import sys
from contextlib import asynccontextmanager
from pathlib import Path

import pytest

from gene import audio_ipv6_proxy as proxy

PUBLIC = '2a00:1450:4001:82a::200e'
OTHER = '2a00:1450:4001:82b::200e'
REFUSED = b'HTTP/1.1 403 Forbidden\r\n'
FAILED = b'HTTP/1.1 502 Bad Gateway\r\n'
OPEN = b'HTTP/1.1 200 Connection established\r\n\r\n'


def request(target='www.youtube.com:443', method='CONNECT', version='HTTP/1.1'):
    return f'{method} {target} {version}\r\nHost: {target}\r\n\r\n'.encode()


class World:
    """Fake name lookups, and a local server behind every address the proxy connects to."""
    def __init__(self):
        self.answers, self.looked_up, self.connected = [PUBLIC], [], []
        self.unreachable, self.upstream, self.port = set(), self.echo, None

    async def echo(self, reader, writer):
        while data := await reader.read(65536):
            writer.write(data)
            await writer.drain()
        writer.close()

    async def client(self):
        return await REAL_OPEN('127.0.0.1', self.port)

    async def ask(self, head):
        reader, writer = await self.client()
        try:
            writer.write(head)
            return await asyncio.wait_for(reader.read(), 5)
        finally:
            writer.close()

    async def tunnel(self, target='www.youtube.com:443'):
        reader, writer = await self.client()
        writer.write(request(target))
        assert await asyncio.wait_for(reader.readexactly(len(OPEN)), 5) == OPEN
        return reader, writer


REAL_OPEN = asyncio.open_connection


@asynccontextmanager
async def running(monkeypatch, own='192.0.2.1', from_host=False):
    world, loop = World(), asyncio.get_running_loop()
    async def behind(reader, writer):
        await world.upstream(reader, writer)
    server = await asyncio.start_server(behind, '127.0.0.1', 0)

    async def getaddrinfo(host, port, *, family=0, type=0, proto=0, flags=0):
        world.looked_up.append((host, port, family))
        if isinstance(world.answers, Exception):
            raise world.answers
        return [(socket.AF_INET6, type, 6, '', (address, port, 0, 0)) for address in world.answers]

    async def open_connection(host, port, **options):
        assert options == {'family': socket.AF_INET6} and port == 443
        world.connected.append(host)
        if host in world.unreachable:
            raise ConnectionRefusedError
        return await REAL_OPEN('127.0.0.1', server.sockets[0].getsockname()[1])

    def listener(address, interface):
        assert (address, interface) == (own, 'br-test')
        sock = socket.socket()
        sock.bind(('127.0.0.1', 0))
        world.port = sock.getsockname()[1]
        return sock
    monkeypatch.setattr(proxy, 'listener', listener)
    # Every client here comes from loopback, so whether it counts as the host is set by the test.
    monkeypatch.setattr(proxy, 'is_host', lambda address: from_host, raising=False)
    monkeypatch.setattr(loop, 'getaddrinfo', getaddrinfo)
    monkeypatch.setattr(proxy.asyncio, 'open_connection', open_connection)
    serving = asyncio.create_task(proxy.serve(own, 'br-test'))
    try:
        while world.port is None:
            await asyncio.sleep(0.01)
        await asyncio.sleep(0.05)
        yield world
    finally:
        serving.cancel()
        await asyncio.gather(serving, return_exceptions=True)
        server.close()


def run(monkeypatch, work, **options):
    async def everything():
        async with running(monkeypatch, **options) as world:
            await asyncio.wait_for(work(world), 20)
    asyncio.run(everything())


@pytest.mark.parametrize('name', ['youtube.com', 'www.youtube.com', 'WWW.YouTube.COM', 'www.youtube.com.',
                                  'googlevideo.com', 'rr3---sn-4g5e6nz7.googlevideo.com', 'a.b.googlevideo.com'])
def test_youtubes_names_are_connected_over_a_checked_ipv6_address(monkeypatch, name):
    async def work(world):
        reader, writer = await world.tunnel(name + ':443')
        writer.write(b'hello')
        assert await reader.readexactly(5) == b'hello'
        writer.close()
        assert world.looked_up == [(name.lower().removesuffix('.'), 443, socket.AF_INET6)]
        assert world.connected == [PUBLIC]  # The address, never the name.
    run(monkeypatch, work)


@pytest.mark.parametrize('head', [
    *(request(name + ':443') for name in (
        'youtube.com.evil.example', 'notyoutube.com', 'evil-googlevideo.com', 'youtu.be', 'example.com', 'localhost',
        '127.0.0.1', '1', '[::1]', '[2a00:1450:4001:82a::200e]', '2a00:1450:4001:82a::200e', 'www.youtube.com..',
        '.youtube.com', 'a..youtube.com', '.', 'user@www.youtube.com', 'evil.example/www.youtube.com',
        'evil.example#.youtube.com', 'a%00.youtube.com', 'a' * 64 + '.youtube.com')),
    *(request('www.youtube.com' + port) for port in ('', ':', ':80', ':22', ':4430', ':0443', ':+443', ':443:443')),
    *(request(method=method) for method in ('GET', 'POST', 'connect', 'OPTIONS')),
    request('http://www.youtube.com/', 'GET'), request(version='HTTP/2'), request(version='HTTP/1.1 x'),
    b'\r\n\r\n', b'\x16\x03\x01\x00\xff\r\n\r\n', b'CONNECT\r\n\r\n', b'CONNECT  www.youtube.com:443 HTTP/1.1\r\n\r\n',
    b'CONNECT www.youtube.com:443\r\n\r\n', b'\r\n' + request(), 'CONNECT ÿ.youtube.com:443 HTTP/1.1\r\n\r\n'.encode()])
def test_everything_else_is_refused_before_any_lookup(monkeypatch, head):
    async def work(world):
        assert (await world.ask(head)).startswith(REFUSED)
        assert not world.looked_up and not world.connected
    run(monkeypatch, work)


@pytest.mark.parametrize('address', [
    '::1', '::', 'fd00::1', 'fc00::1', 'fe80::1', 'fe80::1%eth0', 'ff02::1', '2002:7f00:1::1', '2002:808:808::1',
    '::ffff:127.0.0.1', '::ffff:8.8.8.8', '::8.8.8.8', '64:ff9b::808:808', '2001:db8::1', '2001::1', '100::1'])
def test_only_public_addresses_are_connected(monkeypatch, address):
    async def work(world):
        world.answers = [address]
        assert (await world.ask(request())).startswith(FAILED) and not world.connected
        world.answers = [address, PUBLIC]
        _, writer = await world.tunnel()
        writer.close()
        assert world.connected == [PUBLIC]
    run(monkeypatch, work)


def test_a_name_without_a_reachable_address_fails_and_a_second_address_is_tried(monkeypatch):
    async def work(world):
        for answers in ([], socket.gaierror('no such name'), UnicodeError('label')):
            world.answers = answers
            assert (await world.ask(request())).startswith(FAILED)
        world.answers, world.unreachable = [PUBLIC, OTHER], {PUBLIC, OTHER}
        assert (await world.ask(request())).startswith(FAILED)
        world.unreachable = {PUBLIC}
        _, writer = await world.tunnel()
        writer.close()
        assert world.connected == [PUBLIC, OTHER] * 2
    run(monkeypatch, work)


def test_a_connection_that_takes_too_long_fails(monkeypatch):
    assert (proxy.HEAD_SECONDS, proxy.CONNECT_SECONDS, proxy.IDLE_SECONDS, proxy.CONNECTIONS) == (10, 5, 60, 32)
    monkeypatch.setattr(proxy, 'CONNECT_SECONDS', 0.2)
    async def work(world):
        hang = proxy.asyncio.open_connection
        async def silent(host, port, **options):
            await hang(host, port, **options)
            await asyncio.sleep(60)
        monkeypatch.setattr(proxy.asyncio, 'open_connection', silent)
        assert (await world.ask(request())).startswith(FAILED)
    run(monkeypatch, work)


def test_an_overlong_head_is_cut_off(monkeypatch):
    async def work(world):
        try:
            answer = await world.ask(b'CONNECT www.youtube.com:443 HTTP/1.1\r\nX: ' + b'x' * 20000 + b'\r\n\r\n')
        except ConnectionError:
            answer = b''  # Closed while the rest was still under way.
        assert answer.startswith(REFUSED) or not answer
        assert not world.looked_up
        _, writer = await world.tunnel()
        writer.close()
    run(monkeypatch, work)


@pytest.mark.parametrize('sent', [b'', b'CONNECT www.youtube.com:443 HTTP/1.1\r\n'])
def test_a_client_that_never_finishes_its_head_is_closed(monkeypatch, sent):
    monkeypatch.setattr(proxy, 'HEAD_SECONDS', 0.3)
    async def work(world):
        started = asyncio.get_running_loop().time()
        assert await world.ask(sent) == b''
        assert 0.25 < asyncio.get_running_loop().time() - started < 2 and not world.looked_up
    run(monkeypatch, work)


def test_a_client_that_leaves_before_its_head_is_complete_frees_its_place(monkeypatch):
    monkeypatch.setattr(proxy, 'CONNECTIONS', 1)
    async def work(world):
        _, writer = await world.client()
        writer.write(b'CONNECT')
        writer.close()
        await asyncio.sleep(0.1)
        _, writer = await world.tunnel()
        writer.close()
    run(monkeypatch, work)


@pytest.mark.parametrize('listening', ['127.0.0.1', '192.0.2.1'], ids=['listening-address', 'another-address'])
def test_the_host_itself_is_dropped_whichever_of_its_addresses_it_uses(monkeypatch, listening):
    async def work(world):
        try:
            assert await world.ask(request()) == b''
        except ConnectionError:
            pass
        assert not world.looked_up
    run(monkeypatch, work, own=listening, from_host=True)


@pytest.mark.parametrize('address,problem,own', [
    ('127.0.0.1', None, True), ('192.0.2.1', None, False),
    ('192.0.2.1', 'bind', True), ('192.0.2.1', 'socket', True)])
def test_an_address_is_the_hosts_own_if_it_can_be_bound(monkeypatch, address, problem, own):
    opened, real = [], socket.socket

    class Socket(real):
        def __init__(self, *kind):
            if problem == 'socket':
                raise OSError('Too many open files')
            super().__init__(*kind)
            opened.append(self)

        def bind(self, where):
            if problem == 'bind':
                raise RuntimeError('surprise')
            super().bind(where)
    monkeypatch.setattr(proxy.socket, 'socket', Socket)
    assert proxy.is_host(address) is own
    assert [one.fileno() for one in opened] == ([] if problem == 'socket' else [-1])


@pytest.mark.parametrize('first', ['client', 'server'])
def test_a_half_close_does_not_cut_off_the_other_direction(monkeypatch, first):
    late, received = b'x' * 300_000, []
    async def work(world):
        done = asyncio.Event()
        async def upstream(reader, writer):
            if first == 'server':
                writer.write(b'bye')
                writer.write_eof()
            received.append(await reader.read())
            if first == 'client':
                await asyncio.sleep(0.2)
                writer.write(late)
            writer.close()
            done.set()
        world.upstream = upstream
        reader, writer = await world.tunnel()
        if first == 'client':
            writer.write(b'question')
            writer.write_eof()
            assert await reader.read() == late and received == [b'question']
        else:
            assert await reader.read() == b'bye'
            await asyncio.sleep(0.2)
            writer.write(late)
            writer.write_eof()
            await done.wait()
            assert received == [late]
        writer.close()
    run(monkeypatch, work)


def test_bytes_sent_with_the_head_and_large_transfers_arrive_whole(monkeypatch):
    async def work(world):
        reader, writer = await world.client()
        body = bytes(range(256)) * 8192
        writer.write(request() + b'early')
        assert await reader.readexactly(len(OPEN) + 5) == OPEN + b'early'
        writer.write(body)
        assert await reader.readexactly(len(body)) == body
        writer.close()
    run(monkeypatch, work)


def test_only_a_connection_silent_in_both_directions_is_closed(monkeypatch):
    monkeypatch.setattr(proxy, 'IDLE_SECONDS', 0.5)
    async def work(world):
        closed = asyncio.Event()
        async def upstream(reader, writer):  # Speaks, and hears nothing, for longer than the limit.
            for _ in range(8):
                writer.write(b'.')
                await asyncio.sleep(0.15)
            await reader.read()
            closed.set()
            writer.close()
        world.upstream = upstream
        reader, _ = await world.tunnel()
        started = asyncio.get_running_loop().time()
        assert await reader.read() == b'........'
        assert 1.3 < asyncio.get_running_loop().time() - started < 3
        await asyncio.wait_for(closed.wait(), 2)  # Both sockets are closed.
    run(monkeypatch, work)


@pytest.mark.parametrize('side', ['client', 'server'])
def test_a_reset_on_one_side_closes_the_other(monkeypatch, side):
    async def work(world):
        ended, peers = asyncio.Event(), []
        def reset(writer):
            writer.get_extra_info('socket').setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack('ii', 1, 0))
            writer.transport.abort()
        async def upstream(reader, writer):
            peers.append(writer)
            try:
                await reader.read()
            except ConnectionError:
                pass
            ended.set()
            writer.close()
        world.upstream = upstream
        reader, writer = await world.tunnel()
        await asyncio.sleep(0.05)
        reset(writer if side == 'client' else peers[0])
        if side == 'client':
            await asyncio.wait_for(ended.wait(), 3)
        else:
            try:
                assert await asyncio.wait_for(reader.read(), 3) == b''
            except ConnectionError:
                pass
        writer.close()
    run(monkeypatch, work)


def test_a_client_that_never_reads_is_closed_too(monkeypatch):
    monkeypatch.setattr(proxy, 'IDLE_SECONDS', 0.3)
    monkeypatch.setattr(proxy, 'CLOSE_SECONDS', 0.3)
    monkeypatch.setattr(proxy, 'CONNECTIONS', 1)
    async def work(world):
        async def upstream(reader, writer):
            writer.write(b'x' * 20_000_000)
            try:
                await reader.read()
            except ConnectionError:
                pass
            writer.transport.abort()
        world.upstream = upstream
        with socket.create_connection(('127.0.0.1', world.port)) as stuck:
            stuck.sendall(request())
            await asyncio.sleep(1.5)
            world.upstream = world.echo
            _, writer = await world.tunnel()  # Its place is free again.
            writer.close()
    run(monkeypatch, work)


def test_a_socket_whose_client_never_reads_the_rest_is_really_closed(monkeypatch):
    monkeypatch.setattr(proxy, 'CLOSE_SECONDS', 0.2)
    async def work():
        accepted = asyncio.get_running_loop().create_future()
        server = await asyncio.start_server(lambda reader, writer: accepted.set_result(writer), '127.0.0.1', 0)
        with socket.create_connection(server.sockets[0].getsockname()):
            writer = await accepted
            writer.write(b'x' * 20_000_000)
            await proxy.shut(writer)
            await asyncio.sleep(0.05)
            assert writer.get_extra_info('socket').fileno() == -1
        server.close()
    asyncio.run(asyncio.wait_for(work(), 10))


def test_the_service_silences_asyncios_own_messages(monkeypatch, caplog, capfd):
    async def serve(address, interface):
        proxy.logging.getLogger('asyncio').critical('failed for %s', PUBLIC)
    monkeypatch.setattr(proxy, 'serve', serve)
    monkeypatch.setenv('GENE_SONG_PROXY_LISTEN', '192.0.2.1%br-test')
    try:
        proxy.main()
    finally:
        proxy.logging.disable(proxy.logging.NOTSET)
    output = capfd.readouterr()
    assert not caplog.records and not output.out + output.err


def test_no_more_than_the_allowed_connections_at_once(monkeypatch):
    async def work(world):
        open_ones = [await world.tunnel() for _ in range(32)]
        try:
            assert await world.ask(request()) == b''
        except ConnectionError:
            pass
        assert len(world.connected) == 32
        reader, writer = open_ones[0]
        writer.write(b'still here')
        assert await reader.readexactly(10) == b'still here'
        writer.close()
        await asyncio.sleep(0.2)
        open_ones.append(await world.tunnel())
        for _, writer in open_ones:
            writer.close()
    run(monkeypatch, work)


def test_nothing_about_a_connection_is_logged(monkeypatch, caplog, capfd):
    caplog.set_level('DEBUG', logger='gene')
    async def work(world):
        await world.ask(request('secret.example:443'))
        world.unreachable = {PUBLIC}
        await world.ask(request('secret.youtube.com:443'))
        world.unreachable = set()
        _, writer = await world.tunnel('secret.youtube.com:443')
        writer.close()
    run(monkeypatch, work)
    output = capfd.readouterr()
    assert not output.out + output.err
    assert 'secret' not in caplog.text and PUBLIC not in caplog.text


@pytest.mark.parametrize('setting', [None, '', '192.0.2.1', '192.0.2.1%', '%eth0', '0.0.0.0%eth0', '::1%eth0', '::%eth0',
                                     '192.0.2.256%eth0', '192.0.2%eth0', 'localhost%eth0', '192.0.2.1%eth0 ',
                                     '192.0.2.1:2336%eth0', '192.0.2.1%eth0/../x', '192.0.2.1%' + 'x' * 16])
def test_a_missing_or_malformed_setting_ends_with_one_line(setting):
    root = Path(__file__).resolve().parents[1]
    result = subprocess.run([sys.executable, '-m', 'gene.audio_ipv6_proxy'], text=True, capture_output=True, timeout=30,
                            env={'PYTHONPATH': str(root / 'src'),
                                 **({} if setting is None else {'GENE_SONG_PROXY_LISTEN': setting})})
    assert result.returncode == 1 and not result.stdout
    assert result.stderr == ('Set GENE_SONG_PROXY_LISTEN to <IPv4 address>%<interface>, '
                             'both present on this host.\n')


def test_an_address_the_host_does_not_have_ends_with_the_same_line(monkeypatch):
    def missing(address, interface):
        raise OSError('No such device')
    monkeypatch.setattr(proxy, 'listener', missing)
    monkeypatch.setattr(proxy.logging, 'disable', lambda: None)
    monkeypatch.setenv('GENE_SONG_PROXY_LISTEN', '192.0.2.1%br-test')
    with pytest.raises(SystemExit, match='^Set GENE_SONG_PROXY_LISTEN'):
        proxy.main()


def test_the_socket_is_bound_to_the_address_and_interface(monkeypatch):
    calls = []

    class Socket:
        def __init__(self, *kind):
            calls.append(kind)

        def setsockopt(self, *option):
            calls.append(option)

        def bind(self, address):
            calls.append(address)
    monkeypatch.setattr(proxy.socket, 'SO_BINDTODEVICE', 25, raising=False)
    monkeypatch.setattr(proxy.socket, 'socket', Socket)
    proxy.listener('192.0.2.1', 'br-test')
    assert calls == [(socket.AF_INET, socket.SOCK_STREAM), (socket.SOL_SOCKET, socket.SO_REUSEADDR, 1),
                     (socket.SOL_SOCKET, 25, b'br-test\0'), ('192.0.2.1', 2336)]
