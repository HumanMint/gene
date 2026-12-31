"""Audio preparation on the bot's host, with a private download-only relay as backup."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import ipaddress
import json
import logging
import os
import re
import shutil
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager, suppress
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import httpx
from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from gene.audio_cache import MEDIA_EXTENSIONS, VIDEO_ID, MediaCache, checked

LOG = logging.getLogger('gene.audio.resolver')
YOUTUBE_HOSTS = {'youtube.com', 'www.youtube.com', 'm.youtube.com', 'music.youtube.com', 'youtu.be'}
# A refusal crosses the relay, host and runtime only as one of these fixed codes in this
# header. Upstream text, stream URLs and extractor traces never travel with it.
REFUSAL_HEADER = 'X-Gene-Refusal'
REFUSALS = {'too_long': 'Use a public track no longer than 30 minutes.',
            'too_large': 'This track exceeds the 64 MiB audio limit.',
            'unsupported': 'This source currently supports ordinary public YouTube tracks.'}
# The yt-dlp readers that canonical_query()'s answers reach, directly or handed on. Loading all 1,700 slows every song.
READERS = ('Youtube', 'YoutubeTab', 'YoutubePlaylist', 'YoutubeSearch')
# With a relay: seconds for the local tries and for the whole answer. Red waits 95 s, the audio node 60 s.
LIMITS = {'fast': 10, 'download': (30, 90), 'load': (15, 55)}
# YouTube's words as yt-dlp passes them on. Those that block this host are looked for first.
BLOCKED = re.compile('not a bot|captcha|rate-limited|available, try again later|too many requests|http error 429|being blocked', re.I)
RULED_OUT = re.compile('(?is)^(?!.*in your country).*(private video|is private|(been|was) removed|members.only|channel.s '
                       'members|join this channel|account.*terminated|age.restricted|confirm your age)')


def refusal(reason: str) -> HTTPException:
    return HTTPException(422, REFUSALS[reason], headers={REFUSAL_HEADER: reason})


def local_pause(exc) -> int:
    """Seconds without local tries after this failure. Raises instead when the song itself is refused."""
    if isinstance(exc, HTTPException) and not exc.__cause__:
        if exc.status_code == 429:
            return 0  # This resolver is busy.
        raise exc
    error = exc.__cause__ or exc
    error = (getattr(error, 'exc_info', None) or (None, None))[1] or error
    text = str(getattr(error, 'orig_msg', error))
    if BLOCKED.search(text):
        return 1800
    # yt-dlp marks what YouTube answered about the song as expected; its own format error is not that.
    if not getattr(error, 'expected', False) or text.startswith('Requested format'):
        return 120
    if RULED_OUT.search(text):
        raise refusal('unsupported')
    return 0


def canonical_query(value: str) -> tuple[str, bool]:
    if value.startswith(('ytsearch:', 'ytmsearch:')):
        query = value.split(':', 1)[1].strip()
        if not query:
            raise ValueError('Enter a song name or YouTube link.')
        return 'ytsearch5:' + query, True
    if VIDEO_ID.fullmatch(value):
        return 'https://www.youtube.com/watch?v=' + value, False
    url = urlparse(value)
    if url.scheme != 'https' or url.hostname not in YOUTUBE_HOSTS or url.port not in (None, 443):
        raise ValueError('Only public YouTube links and searches are supported by this source.')
    query = parse_qs(url.query)
    video = url.path.strip('/') if url.hostname == 'youtu.be' else query.get('v', [''])[0]
    if url.path.startswith(('/shorts/', '/live/')):
        video = url.path.split('/')[2]
    if VIDEO_ID.fullmatch(video):
        return 'https://www.youtube.com/watch?v=' + video, False
    playlist = query.get('list', [''])[0]
    if url.path == '/playlist' and re.fullmatch(r'[A-Za-z0-9_-]{10,100}', playlist):
        return 'https://www.youtube.com/playlist?list=' + playlist, False
    raise ValueError('Use a YouTube video or playlist link.')


def public_stream(url: str) -> bool:
    parsed = urlparse(url)
    return (parsed.scheme == 'https' and bool(parsed.hostname)
            and parsed.hostname.endswith('.googlevideo.com') and parsed.port in (None, 443)
            and not parsed.username and not parsed.password)


class QuietLogger:
    blocked = False  # Whether yt-dlp warned of a block during this try. Its text is never kept.

    def debug(self, message):
        pass

    error = debug

    def warning(self, message):
        self.blocked = self.blocked or bool(BLOCKED.search(message))


class Queued(TimeoutError):
    """The time ended before a worker was free: nothing was asked."""


class Query(BaseModel):
    identifier: str = Field(min_length=1, max_length=1000)


def create_app(token: str | None = None, extractor=None, *, cache_dir=None, downloader=None,
               relay_url=None, relay_token=None, relay_only=False, allowed_peer=None,
               transport=None, cache_options=None, limits=LIMITS, song_proxy=None):
    token = token or os.environ.get('GENE_RESOLVER_TOKEN', '')
    if len(token) < 32:
        raise ValueError('Configure a private resolver token before starting')
    if relay_url:
        address = urlparse(relay_url)
        if (address.scheme != 'http' or not address.hostname or address.username or address.password
                or address.path or address.query or address.fragment
                or ipaddress.ip_address(address.hostname) not in ipaddress.ip_network('100.64.0.0/10')
                or len(relay_token or '') < 32):
            raise ValueError('The home relay must use a private Tailscale address and token')
    folder = Path(cache_dir or os.getenv('GENE_AUDIO_CACHE') or Path(__file__).parent / 'media')
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    cache = None if relay_only else MediaCache(folder, **(cache_options or {}))
    transfer_slot = threading.BoundedSemaphore(1)
    slots = threading.BoundedSemaphore(2)
    # One local download at a time, a dropped one included: two Deno runs do not fit in the memory limit.
    downloads, calls = ThreadPoolExecutor(1), ThreadPoolExecutor(8)
    paused_until = {True: 0.0, False: 0.0}  # One pause for the IPv6 round and one for IPv4.
    if relay_only:
        # A restarted relay has no live transfers; remove only its own abandoned directories.
        for old in folder.glob('download-*'):
            if old.is_dir() and not old.is_symlink():
                shutil.rmtree(old)

    @asynccontextmanager
    async def lifespan(app):
        async def cleanup():
            while True:
                await asyncio.sleep(3600)
                await asyncio.to_thread(cache.clean)
        task = asyncio.create_task(cleanup()) if cache else None
        try:
            yield
        finally:
            if task:
                task.cancel()
                with suppress(asyncio.CancelledError):
                    await task

    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
    if allowed_peer:
        @app.middleware('http')
        async def private_peer(request: Request, call_next):
            if not request.client or request.client.host != allowed_peer:
                from fastapi.responses import JSONResponse
                return JSONResponse({'detail': 'Private relay'}, status_code=403)
            return await call_next(request)

    def remote(route, identifier):
        with httpx.Client(timeout=httpx.Timeout(90, connect=5), transport=transport, trust_env=False,
                          follow_redirects=False) as client:
            response = client.post(relay_url + route, json={'identifier': identifier},
                                   headers={'Authorization': 'Bearer ' + relay_token})
            response.raise_for_status()
            return response.json()

    def receive(identifier, destination, maximum):
        digest, size = hashlib.sha256(), 0
        with httpx.Client(timeout=httpx.Timeout(90, connect=5), transport=transport, trust_env=False,
                          follow_redirects=False) as client:
            with client.stream('POST', relay_url + '/transfer', json={'identifier': identifier},
                               headers={'Authorization': 'Bearer ' + relay_token}) as response:
                reason = response.headers.get(REFUSAL_HEADER)
                if response.status_code == 422 and reason in REFUSALS:
                    raise refusal(reason)  # The relay's own text is never read.
                response.raise_for_status()
                extension = response.headers.get('x-gene-extension')
                expected_size = int(response.headers.get('content-length', '0'))
                expected_hash = response.headers.get('x-gene-sha256', '')
                if extension not in MEDIA_EXTENSIONS or not 0 < expected_size <= maximum:
                    raise ValueError('Invalid audio transfer')
                if not re.fullmatch('[a-f0-9]{64}', expected_hash):
                    raise ValueError('Missing audio checksum')
                row = json.loads(base64.b64decode(response.headers['x-gene-metadata'], validate=True))
                if row.get('identifier') != identifier:
                    raise ValueError('Wrong transferred track')
                path = destination / ('audio' + extension)
                started = time.monotonic()
                with path.open('xb') as output:
                    for chunk in response.iter_bytes():
                        size += len(chunk)
                        if size > expected_size or time.monotonic() - started > 90:
                            raise ValueError('Audio transfer exceeded its limit')
                        digest.update(chunk)
                        output.write(chunk)
                    output.flush()
                    os.fsync(output.fileno())
                if size != expected_size or not hmac.compare_digest(digest.hexdigest(), expected_hash):
                    raise ValueError('Incomplete audio transfer')
                return path, row

    def here_first(kind, here, relay, started):
        """Try on this host, over IPv6 first if it has a proxy for that, then ask the backup relay, all
        within the request's limits: (way, answer)."""
        limit, total = limits[kind]
        # Without Deno a song is here in about 2 s, but some are refused; those get the slower way.
        ways = ([('fast', calls, limits['fast']), ('deno', downloads, limit)] if kind == 'download'
                else [('lookup', calls, limit)])
        local_end = time.monotonic() + limit
        def within(pool, seconds, work, *args):
            seconds = min(seconds, started + total - time.monotonic())
            if seconds <= 0:
                raise TimeoutError  # Starts nothing: an unread transfer would keep the relay busy.
            # yt-dlp cannot be interrupted: a dropped call ends by itself and nobody reads its result.
            call = pool.submit(work, *args)
            try:
                return call.result(seconds)
            except TimeoutError:
                if call.cancel():
                    raise Queued from None
                raise

        tried, cut = [], False  # Whether the IPv6 round took some of the time for IPv4.
        for proxy in [song_proxy, None] if song_proxy and not relay_only else [None]:
            for way, pool, seconds in ways:
                name, now, logger = way + ' IPv6' * bool(proxy), time.monotonic(), QuietLogger()
                if now < paused_until[bool(proxy)] or now >= min(local_end, started + total):
                    reason = 'paused' if now < paused_until[bool(proxy)] else 'timeout'
                    tried.append(f'{name} {reason}')
                    break
                try:
                    return name, within(pool, min(seconds, local_end - now), here, name, logger, proxy)
                except Exception as exc:
                    # yt-dlp may only warn of HTTP 429 and then fail with words that don't say so.
                    pause = max(local_pause(exc), 1800 * logger.blocked)
                    queued = isinstance(exc, Queued)  # Behind a dropped try, maybe of the other connection.
                    reason = ('blocked' if pause > 120 else 'busy' if queued else 'timeout' if isinstance(exc, TimeoutError)
                              else 'error' if pause else 'busy' if getattr(exc, 'status_code', 0) == 429 else 'unavailable')
                    tried.append(f'{name} {reason}')
                    # Only a block ends the round after the fast way. Time the IPv6 round took is not IPv4's fault.
                    if (way != 'fast' or pause > 120) and not (
                            cut and reason == 'timeout' or queued and song_proxy):
                        paused_until[bool(proxy)] = max(paused_until[bool(proxy)], time.monotonic() + pause)
                    if pause > 120:
                        break
            if reason == 'unavailable' or reason == 'busy' and not queued:
                break  # Another address of this host changes nothing about that.
            cut = not tried[0].endswith('paused')
        try:
            return 'relay', within(calls, total, relay)
        except HTTPException:
            raise  # A refusal with a fixed code is an answer.
        except Exception as exc:
            reason = ('unreachable' if isinstance(exc, (httpx.ConnectError, httpx.ConnectTimeout))
                      else f'status {exc.response.status_code}' if isinstance(exc, httpx.HTTPStatusError)
                      else 'timeout' if isinstance(exc, (TimeoutError, httpx.TimeoutException)) else 'error')
            LOG.warning('%s failed: %s, relay %s', 'Song' if kind == 'download' else 'Search', ', '.join(tried), reason)
            raise

    def download(result, folder, max_bytes, proxy=None):
        if downloader:
            return downloader(result, folder, max_bytes)
        from yt_dlp import YoutubeDL
        started = time.monotonic()

        def progress(event):
            if event.get('downloaded_bytes', 0) > max_bytes or time.monotonic() - started > 60:
                raise ValueError('Track download exceeded its limit')

        options = {'quiet': True, 'no_warnings': True, 'logger': QuietLogger(), 'cachedir': False,
                   'outtmpl': str(folder / 'audio.%(ext)s'), 'socket_timeout': 10, 'retries': 1,
                   'max_filesize': max_bytes, 'progress_hooks': [progress], 'noplaylist': True,
                   'http_chunk_size': 1024 * 1024, **({'proxy': proxy} if proxy else {})}
        with YoutubeDL(options, auto_init=False) as client:  # The lookup is done: no reader is needed.
            client.process_info(result)
            return Path(client.prepare_filename(result))

    def authenticate(authorization: str = Header(default='')):
        if not hmac.compare_digest(authorization, 'Bearer ' + token):
            raise HTTPException(401, 'Invalid resolver credentials')

    def extract(identifier, *, flat, fast=False, logger=None, proxy=None):
        options = {'quiet': True, 'no_warnings': True, 'logger': logger or QuietLogger(),
                   'skip_download': True, 'noplaylist': not flat, 'playlistend': 100,
                   'extract_flat': 'in_playlist' if flat else False,
                   'format': 'bestaudio' if fast else 'bestaudio/best', 'socket_timeout': 20, 'retries': 1,
                   'extractor_retries': 1, 'cachedir': False, **({'proxy': proxy} if proxy else {}),
                   # Lookups on the bot's host and the fast way do without Deno.
                   'js_runtimes': {} if fast or flat and relay_url else {'deno': {'path': os.getenv('GENE_DENO_PATH', '/opt/homebrew/bin/deno')}}}
        if not slots.acquire(blocking=False):
            raise HTTPException(429, 'Audio extraction is busy. Try again in a moment.')
        try:
            if extractor:
                return extractor(identifier, options)
            from yt_dlp import YoutubeDL
            from yt_dlp.extractor import get_info_extractor
            with YoutubeDL(options, auto_init=False) as client:
                for name in READERS:
                    client.add_info_extractor(get_info_extractor(name))
                return client.extract_info(identifier, download=False)
        except Exception as exc:
            # Do not echo extractor traces, temporary stream URLs or authentication details.
            raise HTTPException(502, 'This public track could not be loaded. Try another track.') from exc
        finally:
            slots.release()

    @app.get('/health')
    def health():
        return {'ok': True}

    @app.post('/load', dependencies=[Depends(authenticate)])
    def load(body: Query):
        started = time.monotonic()
        try:
            identifier, search = canonical_query(body.identifier)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from None
        video = parse_qs(urlparse(identifier).query).get('v', [''])[0]
        if cache and VIDEO_ID.fullmatch(video):
            saved = cache.metadata(video)
            if saved:
                return {'tracks': [saved], 'search': False, 'playlist': False, 'name': 'YouTube'}
        def lookup(way=None, logger=None, proxy=None):
            result = extract(identifier, flat=True, logger=logger, proxy=proxy)
            rows = result.get('entries') if result.get('_type') in ('playlist', 'multi_video') else [result]
            tracks = []
            for row in rows or []:
                if not row or not VIDEO_ID.fullmatch(row.get('id', '')):
                    continue
                tracks.append({'identifier': row['id'], 'title': row.get('title') or 'YouTube track',
                               'author': row.get('uploader') or row.get('channel') or 'YouTube',
                               'length': int((row.get('duration') or 0) * 1000),
                               'uri': 'https://www.youtube.com/watch?v=' + row['id']})
            return {'tracks': tracks, 'search': search, 'playlist': 'entries' in result,
                    'name': result.get('title') or 'YouTube'}
        try:
            if relay_url:
                return here_first('load', lookup, lambda: remote('/load', body.identifier), started)[1]
        except HTTPException:
            raise
        except Exception:
            raise HTTPException(502, 'The home download relay is unavailable. Cached tracks still work.') from None
        return lookup()

    def prepare(identifier, folder, max_bytes, fast=False, logger=None, proxy=None):
        for attempt in range(2):
            result = extract('https://www.youtube.com/watch?v=' + identifier, flat=False, fast=fast,
                             logger=logger, proxy=proxy)
            duration = result.get('duration') or 0
            if fast and not (result.get('is_live') or public_stream(result.get('url', ''))
                             and result.get('protocol') == 'https' and duration > 0):
                raise ValueError('No usable stream without Deno')
            if result.get('is_live') or not public_stream(result.get('url', '')):
                raise refusal('unsupported')
            if duration > 1800:
                raise refusal('too_long')
            if result.get('protocol') != 'https' or not duration > 0:
                raise refusal('unsupported')
            if (result.get('filesize') or 0) > max_bytes:
                raise refusal('too_large')
            if relay_url and (result.get('id') != identifier or not folder.is_dir()):
                raise ValueError('Another video, or this try was dropped')
            try:
                path = download(result, folder, max_bytes, proxy)
                if relay_url and path.exists() and path.stat().st_size != (result.get('filesize') or path.stat().st_size):
                    raise ValueError('Incomplete download')
                return path, {'identifier': identifier, 'title': (result.get('title') or 'YouTube track')[:300],
                    'author': (result.get('uploader') or result.get('channel') or 'YouTube')[:300],
                    'length': int(result['duration'] * 1000),
                    'uri': 'https://www.youtube.com/watch?v=' + identifier}
            except (ValueError, HTTPException):
                raise
            except Exception:
                if attempt or fast:
                    raise
                # Refresh a rejected/expired stream URL and discard its partial transfer.
                for path in folder.iterdir():
                    if path.is_file():
                        path.unlink()

    class TransferResponse(FileResponse):
        async def __call__(self, scope, receive, send):
            # Read the file here so cleanup cannot race a server-side path-send extension.
            scope = {**scope, 'extensions': {key: value for key, value in scope.get('extensions', {}).items()
                                           if key != 'http.response.pathsend'}}
            try:
                await super().__call__(scope, receive, send)
            finally:
                # Runs on success, interrupted sends, and client disconnects.
                self.temporary.cleanup()
                transfer_slot.release()

    @app.post('/transfer', dependencies=[Depends(authenticate)])
    def transfer(body: Query):
        if not relay_only:
            raise HTTPException(404, 'Not a download relay')
        if not VIDEO_ID.fullmatch(body.identifier):
            raise HTTPException(400, 'A video ID is required')
        if not transfer_slot.acquire(blocking=False):
            raise HTTPException(429, 'The home downloader is busy. Try again shortly.')
        temporary = tempfile.TemporaryDirectory(prefix='download-', dir=folder)
        try:
            path, row = prepare(body.identifier, Path(temporary.name), 64 * 1024 * 1024)
            checked(path, Path(temporary.name), 64 * 1024 * 1024)
            with path.open('rb') as source:
                digest = hashlib.file_digest(source, 'sha256').hexdigest()
            response = TransferResponse(path, media_type='application/octet-stream', headers={
                'X-Gene-Extension': path.suffix, 'X-Gene-SHA256': digest,
                'X-Gene-Metadata': base64.b64encode(json.dumps(row).encode()).decode()})
            response.temporary = temporary
            return response
        except Exception as exc:
            temporary.cleanup()
            transfer_slot.release()
            if isinstance(exc, HTTPException):
                raise
            raise HTTPException(502, 'This track could not be downloaded.') from None

    def prepared(body: Query, *, ttl=7200):
        started, rows = time.monotonic(), []
        if not cache:
            raise HTTPException(404, "Playback runs on the bot's host")
        if not VIDEO_ID.fullmatch(body.identifier):
            raise HTTPException(400, 'A video ID is required')
        def obtain(folder, maximum):
            def here(way, logger, proxy):
                own = folder / way  # Apart from the next way's file, which may follow while this try still runs.
                own.mkdir()
                path, row = prepare(body.identifier, own, maximum, way.startswith('fast'), logger, proxy)
                return checked(path, own, maximum), row
            if relay_url:
                way, (path, row) = here_first('download', here, lambda: receive(body.identifier, folder, maximum), started)
                path = path.replace(folder / path.name)
                LOG.warning('Song fetched: %s', way)  # The level that uvicorn's settings in main() let through.
            else:
                path, row = prepare(body.identifier, folder, maximum)
            rows.append(row)
            return path
        try:
            if not cache.lock.acquire(timeout=limits['download'][1] if relay_url else -1):
                here_first('download', None, None, started)  # Starts nothing: raises, with its line in the log.
            try:
                path = cache.get(body.identifier, obtain)
                if rows:
                    cache.save_metadata(body.identifier, rows[0])
                lease = cache.pin(body.identifier, ttl=ttl)
            finally:
                cache.lock.release()
        except HTTPException:
            raise
        except Exception:
            raise HTTPException(502, 'This track could not be prepared. Try again or choose another track.') from None
        return {'path': str(path), 'lease': lease}

    @app.post('/resolve', dependencies=[Depends(authenticate)])
    def resolve(body: Query):
        return prepared(body)

    @app.post('/prepare', dependencies=[Depends(authenticate)])
    def prepare_selected(body: Query):
        # A short durable pin spans transport handoff. The source then takes its own
        # playback lease. Orphaned handoffs expire without periodic work.
        prepared(body, ttl=180)
        return {'ready': True}

    @app.post('/release', dependencies=[Depends(authenticate)])
    def release(body: Query):
        if cache:
            cache.release(body.identifier)
        return {'ok': True}

    return app


def main():
    import uvicorn
    relay_only = os.getenv('GENE_RELAY_ONLY') == 'true'
    options = {} if relay_only else {
        'max_bytes': int(os.getenv('GENE_AUDIO_CACHE_BYTES', str(256 * 1024 * 1024))),
        'ttl': int(os.getenv('GENE_AUDIO_CACHE_TTL', '604800')),
        'reserve_bytes': int(os.getenv('GENE_AUDIO_RESERVE_BYTES', str(2 * 1024**3)))}
    app = create_app(relay_url=os.getenv('GENE_RELAY_URL'),
                     relay_token=os.getenv('GENE_RELAY_TOKEN'), relay_only=relay_only,
                     allowed_peer=os.getenv('GENE_RELAY_PEER'), cache_options=options,
                     song_proxy=os.getenv('GENE_SONG_PROXY') or None)
    config = uvicorn.Config(app, host=os.getenv('GENE_RESOLVER_BIND', '127.0.0.1'),
                            port=int(os.getenv('GENE_RESOLVER_PORT', '2334')),
                            access_log=False, log_level='warning', proxy_headers=False)
    if relay_only:
        from gene.audio_relay_server import DownloadRelayServer
        DownloadRelayServer(config).run()
    else:
        uvicorn.Server(config).run()


if __name__ == '__main__':
    main()
