import asyncio
import base64
import hashlib
import io
import json
import os
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import httpx
import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from gene.audio_cache import MediaCache
from gene.audio_resolver import LIMITS, Query, canonical_query, create_app, public_stream
from gene.runtime_audio import FAILED, AudioPreparation

ID = 'aBcDeFgH123'
SECOND = 'bBcDeFgH123'
TOKEN = 'x' * 40
HEADERS = {'Authorization': 'Bearer ' + TOKEN}
ROW = {'identifier': ID, 'title': 'Song', 'author': 'Artist', 'length': 174000,
       'uri': 'https://www.youtube.com/watch?v=' + ID}


def extractor():
    return Mock(return_value={'id': ID, 'title': 'Song', 'uploader': 'Artist',
                             'url': 'https://rr1.googlevideo.com/audio',
                             'duration': 174, 'protocol': 'https'})


def download(result, folder, maximum):
    path = folder / 'audio.webm'
    path.write_bytes(b'complete audio')
    return path


def relay(tmp_path, **kwargs):
    return create_app(TOKEN, extractor(), cache_dir=tmp_path, downloader=download,
                      relay_only=True, **kwargs)


def packet(content=b'complete audio'):
    return {'content-length': str(len(content)), 'x-gene-extension': '.webm',
            'x-gene-sha256': hashlib.sha256(content).hexdigest(),
            'x-gene-metadata': base64.b64encode(json.dumps(ROW).encode()).decode()}


def host(tmp_path, handler, extraction=None, **kwargs):
    """The bot's host with a stand-in relay. Without an extractor of its own, every local try fails."""
    if 'limits' in kwargs:  # A short local limit leaves a third of it for the fast way.
        kwargs['limits'] = {'fast': kwargs['limits']['download'][0] / 3, **kwargs['limits']}
    return TestClient(create_app(TOKEN, extraction or Mock(side_effect=RuntimeError('local')), cache_dir=tmp_path,
        relay_url='http://100.64.0.1:2334', relay_token='y' * 40,
        transport=httpx.MockTransport(handler), **kwargs))


def stand_in_relay(calls):
    """A relay that has every song and records what it was asked."""
    def handler(request):
        identifier = json.loads(request.content)['identifier']
        calls.append((request.url.path, identifier))
        if request.url.path == '/load':
            return httpx.Response(200, json={'tracks': [{**ROW, 'title': 'From the relay'}], 'search': True,
                                             'playlist': True, 'name': 'YouTube'})
        row = {**ROW, 'identifier': identifier, 'title': 'From the relay'}
        return httpx.Response(200, content=b'relay audio!!!', headers={**packet(b'relay audio!!!'),
            'x-gene-metadata': base64.b64encode(json.dumps(row).encode()).decode()})
    return handler


def any_song(identifier, options):
    return {**extractor()(), 'id': identifier[-11:]}


def youtube_says(reason, expected=True):
    """yt-dlp's DownloadError: the extractor's own error, with its words, travels in exc_info."""
    inner = type('ExtractorError', (Exception,), {'orig_msg': reason, 'expected': expected})(reason)
    outer = RuntimeError('ERROR: [youtube] ' + ID + ': ' + reason + ' https://rr1.googlevideo.com/?signature=private')
    outer.exc_info = (type(inner), inner, None)
    return outer


def ways(extraction):
    """The way of each local try, in order: the fast one has no JavaScript runtime."""
    return ['deno' if call.args[1]['js_runtimes'] else 'fast' for call in extraction.call_args_list]


def ask(client, route='/prepare', identifier=ID):
    return client.post(route, headers=HEADERS, json={'identifier': identifier})


def test_home_relay_serves_complete_file_then_deletes_it(tmp_path):
    with TestClient(relay(tmp_path)) as client:
        assert client.post('/transfer', json={'identifier': ID}).status_code == 401
        response = client.post('/transfer', headers=HEADERS, json={'identifier': ID})
        assert response.content == b'complete audio'
        assert response.headers['x-gene-sha256'] == hashlib.sha256(response.content).hexdigest()
        assert not list(tmp_path.iterdir())
        assert client.post('/resolve', headers=HEADERS, json={'identifier': ID}).status_code == 404


def test_relay_deletes_interrupted_sends_and_releases_its_single_slot(tmp_path):
    app = relay(tmp_path)
    transfer = next(route.endpoint for route in app.routes if route.path == '/transfer')
    response = transfer(Query(identifier=ID))
    assert list(tmp_path.glob('download-*'))
    with pytest.raises(HTTPException) as busy:
        transfer(Query(identifier=SECOND))
    assert busy.value.status_code == 429

    async def fail_send(message):
        raise ConnectionError('receiver disappeared')
    async def receive():
        return {'type': 'http.disconnect'}
    scope = {'type': 'http', 'method': 'POST', 'headers': [], 'asgi': {'spec_version': '2.4'}}
    with pytest.raises(ConnectionError):
        asyncio.run(response(scope, receive, fail_send))
    assert not list(tmp_path.iterdir())
    with TestClient(app) as client:
        assert client.post('/transfer', headers=HEADERS, json={'identifier': ID}).status_code == 200


def test_relay_cleans_restart_debris_and_rejects_other_peers(tmp_path):
    old = tmp_path / 'download-interrupted'
    old.mkdir()
    (old / 'partial').write_bytes(b'partial')
    untouched = tmp_path / 'unrelated'
    untouched.mkdir()
    app = relay(tmp_path, allowed_peer='100.64.0.2')
    assert not old.exists() and untouched.exists()
    with TestClient(app, client=('100.64.0.3', 1234)) as client:
        assert client.post('/transfer', headers=HEADERS, json={'identifier': ID}).status_code == 403
    with TestClient(app, client=('100.64.0.2', 1234)) as client:
        assert client.post('/transfer', headers=HEADERS, json={'identifier': ID}).status_code == 200


def test_broken_download_leaves_no_files_and_can_retry(tmp_path):
    def fail(result, folder, maximum):
        (folder / 'audio.part').write_bytes(b'partial')
        raise ValueError('failed')
    with TestClient(create_app(TOKEN, extractor(), cache_dir=tmp_path,
                              downloader=fail, relay_only=True)) as client:
        for _ in range(2):
            assert client.post('/transfer', headers=HEADERS, json={'identifier': ID}).status_code == 502
            assert not list(tmp_path.iterdir())


def test_host_caches_verified_file_and_metadata_without_further_mac_requests(tmp_path):
    calls = []
    def handler(request):
        assert request.headers['Authorization'] == 'Bearer ' + 'y' * 40
        assert request.url.path == '/transfer'
        calls.append(request)
        return httpx.Response(200, headers=packet(), content=b'complete audio')
    client = host(tmp_path, handler)
    request = {'headers': HEADERS, 'json': {'identifier': ID}}
    first = client.post('/resolve', **request).json()
    assert Path(first['path']).read_bytes() == b'complete audio'
    assert len(first['lease']) == 32
    assert client.post('/resolve', **request).json()['path'] == first['path']
    # A new resolver process can play by saved link with the home Mac offline.
    offline = host(tmp_path, lambda r: (_ for _ in ()).throw(ConnectionError('Mac offline')))
    assert offline.post('/load', **request).json()['tracks'] == [ROW]
    assert offline.post('/resolve', **request).status_code == 200
    assert len(calls) == 1
    assert not list(tmp_path.glob('download-*'))
    assert client.post('/release', headers=HEADERS, json={'identifier': first['lease']}).status_code == 200
    assert first['lease'] not in json.loads((tmp_path / '.leases.json').read_text())


@pytest.mark.parametrize('change', ['checksum', 'short', 'oversized', 'extension', 'wrong_track', 'redirect'])
def test_host_rejects_bad_transfers_without_publishing_a_file(tmp_path, change):
    headers = packet()
    content = b'complete audio'
    status = 200
    if change == 'checksum':
        headers['x-gene-sha256'] = '0' * 64
    elif change == 'short':
        content = b'partial'
    elif change == 'oversized':
        headers['content-length'] = str(65 * 1024**2)
    elif change == 'extension':
        headers['x-gene-extension'] = '/../outside'
    elif change == 'wrong_track':
        headers['x-gene-metadata'] = base64.b64encode(json.dumps({**ROW, 'identifier': SECOND}).encode()).decode()
    elif change == 'redirect':
        status = 302
        headers['location'] = 'http://127.0.0.1/private'
    client = host(tmp_path, lambda r: httpx.Response(status, headers=headers, content=content))
    assert client.post('/resolve', headers=HEADERS, json={'identifier': ID}).status_code == 502
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize('reason', ['private failure', 'Video unavailable', 'Sign in to confirm you’re not a bot'])
def test_when_both_ways_fail_the_answer_is_fixed_and_private(tmp_path, caplog, capfd, reason):
    client = host(tmp_path, lambda r: httpx.Response(502, text='private failure'),
                  Mock(side_effect=youtube_says(reason)))
    for route, message in (('/load', 'The home download relay is unavailable. Cached tracks still work.'),
                           ('/resolve', 'This track could not be prepared. Try again or choose another track.')):
        response = ask(client, route)
        assert response.status_code == 502 and response.json() == {'detail': message}
        assert 'x-gene-refusal' not in response.headers
    output = capfd.readouterr()
    for text in (reason, 'private', 'googlevideo'):
        assert text not in caplog.text + output.out + output.err
    assert not list(tmp_path.iterdir())


def write_track(folder, limit):
    path = folder / 'audio.webm'
    path.write_bytes(b'x' * 20)
    return path


def test_week_retention_refreshes_on_play_and_expires_after_idle_week(tmp_path, monkeypatch):
    now = time.time()
    monkeypatch.setattr('gene.audio_cache.time.time', lambda: now)
    cache = MediaCache(tmp_path, track_bytes=20, ttl=7 * 86400)
    path = cache.get(ID, write_track)
    os.utime(path, (now - 6 * 86400, now - 6 * 86400))
    producer = Mock(side_effect=write_track)
    assert cache.get(ID, producer) == path
    producer.assert_not_called()
    now += 6 * 86400
    cache.clean()
    assert path.exists()
    now += 2 * 86400
    cache.clean()
    assert not path.exists()


def test_lru_eviction_protects_playback_and_persists_leases_across_restart(tmp_path):
    def large(folder, limit):
        path = folder / 'audio.webm'
        path.write_bytes(b'x' * 20000)
        return path
    cache = MediaCache(tmp_path, max_bytes=100000, track_bytes=20000)
    first = cache.get(ID, large)
    second = cache.get(SECOND, large)
    os.utime(first, (time.time() - 100, time.time() - 100))
    lease = cache.pin(ID)
    restarted = MediaCache(tmp_path, max_bytes=50000, track_bytes=20000)
    restarted.get('cBcDeFgH123', large)
    assert first.exists() and not second.exists()
    restarted.release(lease)
    restarted.max_bytes = 30000
    restarted.get('dBcDeFgH123', large)
    assert not first.exists()


def test_expiry_waits_for_active_playback_and_crashed_lease_eventually_expires(tmp_path, monkeypatch):
    now = time.time()
    cache = MediaCache(tmp_path, track_bytes=20, ttl=60)
    path = cache.get(ID, write_track)
    cache.pin(ID)
    os.utime(path, (now - 61, now - 61))
    cache.clean()
    assert path.exists()
    monkeypatch.setattr('gene.audio_cache.time.time', lambda: now + 7201)
    cache.clean()
    assert not path.exists()


def test_free_space_reserve_and_partial_bytes_prevent_new_download(tmp_path, monkeypatch):
    disk = Mock(free=4146)
    monkeypatch.setattr('gene.audio_cache.shutil.disk_usage', lambda p: disk)
    cache = MediaCache(tmp_path, max_bytes=10000, track_bytes=20, reserve_bytes=40)
    producer = Mock()
    with pytest.raises(HTTPException):
        cache.get(ID, producer)
    producer.assert_not_called()
    disk.free = 100000
    partial = tmp_path / 'download-incomplete'
    partial.mkdir()
    (partial / 'part').write_bytes(b'x' * 60)
    cache.max_bytes = 4166
    with pytest.raises(HTTPException):
        cache.get(ID, producer)
    producer.assert_not_called()


@pytest.mark.parametrize('url,token', [
    ('http://example.com:2335', 'x' * 40),
    ('http://127.0.0.1:2335', 'x' * 40),
    ('http://100.64.0.1:2335/redirect', 'x' * 40),
    ('http://100.64.0.1:2335', 'short'),
])
def test_home_connection_rejects_public_destinations_and_weak_credentials(tmp_path, url, token):
    with pytest.raises(ValueError):
        create_app(TOKEN, cache_dir=tmp_path, relay_url=url, relay_token=token)


def test_preparation_downloads_once_and_keeps_a_short_handoff_pin(tmp_path):
    calls = []
    def handler(request):
        calls.append(request.url.path)
        return httpx.Response(200, content=b'complete audio', headers=packet())
    client = host(tmp_path, handler)
    body = {'identifier': ID}
    assert client.post('/prepare', json=body).status_code == 401
    assert client.post('/prepare', headers=HEADERS, json=body).json() == {'ready': True}
    leases = json.loads((tmp_path/'.leases.json').read_text())
    assert all(0 < lease['until']-time.time() <= 180 for lease in leases.values())
    resolved = client.post('/resolve', headers=HEADERS, json=body).json()
    assert Path(resolved['path']).read_bytes() == b'complete audio'
    assert calls == ['/transfer']


def test_prepare_publishes_a_complete_local_file_and_reuses_it_without_extraction(tmp_path):
    extraction, downloader = extractor(), Mock(side_effect=download)
    client = TestClient(create_app(TOKEN, extraction, cache_dir=tmp_path, downloader=downloader))
    request = {'headers': HEADERS, 'json': {'identifier': ID}}
    first = client.post('/resolve', **request)
    assert first.status_code == 200
    assert first.json()['path'] == str(tmp_path / 'aBcDeFgH123.webm')
    assert len(first.json()['lease']) == 32
    assert client.post('/resolve', **request).json()['path'] == first.json()['path']
    extraction.assert_called_once()
    downloader.assert_called_once()


def test_partial_or_oversized_downloads_are_removed_and_can_be_retried(tmp_path):
    cache = MediaCache(tmp_path, max_bytes=10000, track_bytes=20)
    def broken(folder, limit):
        (folder / 'audio.webm.part').write_bytes(b'incomplete')
        raise RuntimeError('failed transfer')
    with pytest.raises(RuntimeError):
        cache.get(ID, broken)
    assert not list(tmp_path.iterdir())
    def too_big(folder, limit):
        path = folder / 'audio.webm'
        path.write_bytes(b'x' * 21)
        return path
    with pytest.raises(ValueError):
        cache.get(ID, too_big)
    assert not list(tmp_path.iterdir())
    assert cache.get(ID, write_track).read_bytes() == b'x' * 20


def test_cache_deduplicates_concurrent_downloads_and_protects_recent_tracks(tmp_path):
    cache = MediaCache(tmp_path, max_bytes=4120, track_bytes=20)
    producer = Mock(side_effect=write_track)
    with ThreadPoolExecutor(max_workers=2) as pool:
        paths = list(pool.map(lambda _: cache.get(ID, producer), range(2)))
    assert paths[0] == paths[1]
    producer.assert_called_once()
    cache.pin(ID)
    with pytest.raises(HTTPException, match='cache is full'):
        cache.get(SECOND, producer)
    assert paths[0].exists()


def test_cache_expires_old_files_and_rejects_paths_outside_its_directory(tmp_path):
    cache = MediaCache(tmp_path / 'cache', max_bytes=10000, track_bytes=20, ttl=60)
    stale = cache.folder / 'zBcDeFgH123.webm'
    stale.write_bytes(b'x' * 20)
    os.utime(stale, (time.time() - 61, time.time() - 61))
    outside = tmp_path / 'outside.webm'
    outside.write_bytes(b'audio')
    with pytest.raises(ValueError):
        cache.get(ID, lambda folder, limit: outside)
    assert not stale.exists()
    assert outside.exists()


def test_failed_transfer_retries_once_with_fresh_metadata_and_no_partial_file(tmp_path):
    extraction, attempts = extractor(), []
    def flaky(result, folder, maximum):
        assert not list(folder.iterdir())
        attempts.append(1)
        path = folder / 'audio.webm'
        path.write_bytes(b'audio')
        if len(attempts) == 1:
            raise ConnectionError('temporary transfer failure')
        return path
    client = TestClient(create_app(TOKEN, extraction, cache_dir=tmp_path, downloader=flaky))
    response = client.post('/resolve', headers=HEADERS, json={'identifier': ID})
    assert response.status_code == 200
    assert extraction.call_count == 2
    assert (tmp_path / 'aBcDeFgH123.webm').read_bytes() == b'audio'


@pytest.mark.parametrize('query', ['http://127.0.0.1/admin', 'file:///etc/passwd',
    'https://youtube.com.evil.example/watch?v=aBcDeFgH123', 'https://www.youtube.com:8080/watch?v=aBcDeFgH123',
    'https://evil.example/https://youtube.com/watch?v=aBcDeFgH123', 'ytsearch: '])
def test_non_youtube_inputs_are_rejected(query):
    with pytest.raises(ValueError):
        canonical_query(query)


def test_search_is_bounded_and_video_links_are_canonicalized():
    assert canonical_query('ytsearch:example music') == ('ytsearch5:example music', True)
    assert canonical_query('https://youtu.be/aBcDeFgH123?t=12') == (
        'https://www.youtube.com/watch?v=aBcDeFgH123', False)
    assert canonical_query('https://www.youtube.com/shorts/aBcDeFgH123')[0].endswith('v=aBcDeFgH123')


def test_resolver_requires_auth_and_never_uses_personal_cookies(tmp_path):
    extraction = Mock(return_value={'_type': 'playlist', 'title': 'Search', 'entries': [
        {'id': ID, 'title': 'Track', 'duration': 120}, None]})
    client = TestClient(create_app(TOKEN, extraction, cache_dir=tmp_path))
    assert client.post('/load', json={'identifier': 'ytsearch:music'}).status_code == 401
    extraction.assert_not_called()
    result = client.post('/load', headers=HEADERS, json={'identifier': 'ytsearch:music'})
    assert result.status_code == 200
    assert result.json()['tracks'][0]['length'] == 120000
    options = extraction.call_args.args[1]
    assert not options.get('cookiefile') and not options.get('cookiesfrombrowser')
    assert options['playlistend'] == 100


@pytest.mark.parametrize('url', ['http://127.0.0.1/private', 'https://googlevideo.com.evil.example/a',
    'https://rr1.googlevideo.com:9000/a', 'https://user:password@rr1.googlevideo.com/a'])
def test_resolved_media_cannot_target_private_or_arbitrary_hosts(tmp_path, url):
    assert not public_stream(url)
    client = TestClient(create_app(TOKEN, Mock(return_value={'url': url}), cache_dir=tmp_path))
    result = client.post('/resolve', headers=HEADERS, json={'identifier': ID})
    assert result.status_code == 422


def test_extractor_failures_do_not_leak_tracebacks_or_temporary_urls(tmp_path):
    client = TestClient(create_app(TOKEN, Mock(side_effect=RuntimeError('private extractor diagnostic')), cache_dir=tmp_path))
    result = client.post('/resolve', headers=HEADERS, json={'identifier': ID})
    assert result.status_code == 502
    assert 'private extractor diagnostic' not in result.text


class Clock:
    """time.monotonic with a shift, so a pause can pass without waiting."""
    def __init__(self, monkeypatch):
        self.shift, real = 0, time.monotonic
        monkeypatch.setattr('gene.audio_resolver.time.monotonic', lambda: real() + self.shift)


def test_a_song_and_a_search_are_answered_here_without_asking_the_relay(tmp_path):
    calls, extraction = [], Mock(side_effect=any_song)
    client = host(tmp_path, stand_in_relay(calls), extraction, downloader=download)
    path = Path(ask(client, '/resolve').json()['path'])
    assert path == tmp_path / (ID + '.webm') and path.read_bytes() == b'complete audio'
    assert ask(client, '/load').json()['tracks'] == [ROW]  # The saved metadata of the local download.
    extraction.side_effect = None
    extraction.return_value = {'_type': 'playlist', 'title': 'Search', 'entries': [{'id': SECOND, 'title': 'Found'}]}
    found = ask(client, '/load', 'ytsearch:music').json()
    assert [row['title'] for row in found['tracks']] == ['Found'] and found['search']
    assert not calls and not list(tmp_path.glob('download-*'))
    assert ways(extraction) == ['fast', 'fast']  # Neither started a JavaScript runtime.
    # Without an audio-only format the fast way goes on to Deno instead of taking worse sound.
    assert extraction.call_args_list[0].args[1]['format'] == 'bestaudio'


@pytest.mark.parametrize('reason,pause', [
    ('Sign in to confirm you’re not a bot. Use --cookies for the authentication', 1800),
    ("Sign in to confirm you're not a bot", 1800),
    ('Video unavailable. YouTube is requiring a captcha challenge before playback', 1800),
    ("This content isn't available, try again later. The current session has been rate-limited by YouTube", 1800),
    ('This content isn’t available, try again later.', 1800),
    ('Unable to download API page: HTTP Error 429: Too Many Requests', 1800),
    ('Unable to download API page: HTTP Error 503: Service Unavailable', 120),
    ('unable to download video data: HTTP Error 403: Forbidden', 120),
    ('Requested format is not available. Use --list-formats for a list of available formats', 120),
])
@pytest.mark.parametrize('route', ['/prepare', '/load'])
def test_a_blocked_or_broken_local_try_pauses_and_the_relay_answers(tmp_path, monkeypatch, reason, pause, route):
    clock, calls = Clock(monkeypatch), []
    extraction = Mock(side_effect=youtube_says(reason, expected='Error' not in reason))
    client = host(tmp_path, stand_in_relay(calls), extraction, downloader=download)
    assert ask(client, route).status_code == 200
    tried = ways(extraction)  # A block ends the local tries at once; anything else gets its try with Deno.
    assert tried == (['fast', 'deno'] if route == '/prepare' and pause == 120 else ['fast']) and len(calls) == 1
    extraction.side_effect = any_song
    clock.shift = pause - 5
    assert ask(client, '/prepare', SECOND).status_code == 200
    assert ask(client, '/load', 'ytsearch:music').status_code == 200
    assert ways(extraction) == tried and len(calls) == 3  # Straight to the relay.
    clock.shift = pause + 1
    assert ask(client, '/prepare', 'cBcDeFgH123').status_code == 200
    assert ways(extraction) == [*tried, 'fast'] and len(calls) == 3


@pytest.mark.parametrize('reason', [
    'Private video. Sign in if you’ve been granted access to this video', 'This video is private',
    'Video unavailable. This video has been removed by the uploader',
    "This video has been removed for violating YouTube's policy on hate speech",
    'Join this channel to get access to members-only content like this video, and other exclusive perks.',
    'This video is available to this channel’s members on level: Fan (or any higher level).',
    'Video unavailable. This video is no longer available because the YouTube account associated with this video '
    'has been terminated.',
    'Sign in to confirm your age. This video may be inappropriate for some users.',
    'This video is age-restricted and only available on YouTube',
])
def test_a_song_youtube_rules_out_is_refused_without_asking_the_relay(tmp_path, reason):
    calls, extraction = [], Mock(side_effect=youtube_says(reason))
    client = host(tmp_path, stand_in_relay(calls), extraction, downloader=download)
    for route in ('/prepare', '/load'):
        response = ask(client, route)
        assert response.status_code == 422 and response.headers['x-gene-refusal'] == 'unsupported'
        assert reason not in response.text
    assert ways(extraction) == ['fast', 'fast']  # One try for each route: no other way was asked.
    extraction.side_effect = any_song
    assert ask(client, '/prepare', SECOND).status_code == 200 and not calls


@pytest.mark.parametrize('change,code', [({'duration': 1801}, 'too_long'), ({'filesize': 65 * 1024**2}, 'too_large'),
                                         ({'is_live': True}, 'unsupported')])
def test_a_local_refusal_is_final_and_pauses_nothing(tmp_path, change, code):
    calls, extraction = [], Mock(side_effect=lambda *a: {**any_song(*a), **change})
    client = host(tmp_path, stand_in_relay(calls), extraction, downloader=download)
    response = ask(client)
    assert response.status_code == 422 and response.headers['x-gene-refusal'] == code
    assert ways(extraction) == ['fast']
    extraction.side_effect = any_song
    assert ask(client, '/prepare', SECOND).status_code == 200 and not calls


@pytest.mark.parametrize('reason', [
    'Video unavailable', 'This video is not available', 'This video is no longer available',
    'The uploader has not made this video available in your country',
    'Video unavailable. This video has been removed in your country on copyright grounds',
    'Some words YouTube has never used before'])
def test_a_song_not_available_here_is_asked_of_the_relay_once_and_the_next_starts_here(tmp_path, reason):
    calls, extraction = [], Mock(side_effect=youtube_says(reason))
    client = host(tmp_path, stand_in_relay(calls), extraction, downloader=download)
    assert Path(ask(client, '/resolve').json()['path']).read_bytes() == b'relay audio!!!'
    assert calls == [('/transfer', ID)]
    extraction.side_effect = any_song
    assert ask(client, '/prepare', SECOND).status_code == 200
    assert calls == [('/transfer', ID)] and ways(extraction) == ['fast', 'deno', 'fast']


@pytest.mark.parametrize('failure,status,asked,next_here', [
    ('Sign in to confirm you’re not a bot. This helps protect our community. Learn more', 200, 1, False),
    ("Private video. Sign in if you've been granted access to this video", 422, 0, True),
    ('country', 200, 1, True), ('Video unavailable', 200, 1, True),
    ('network', 200, 1, False), ('HTTP 429', 200, 1, False)])
def test_errors_the_installed_yt_dlp_builds_are_read_like_the_stand_ins(tmp_path, failure, status, asked, next_here):
    yt_dlp = pytest.importorskip('yt_dlp')
    from yt_dlp.extractor.common import InfoExtractor
    from yt_dlp.networking import Response
    from yt_dlp.networking.exceptions import HTTPError, TransportError
    from yt_dlp.utils import ExtractorError

    from gene.audio_resolver import QuietLogger

    class SongIE(InfoExtractor):
        _VALID_URL = r'https://www\.youtube\.com/watch\?v=(?P<id>[\w-]+)'

        def _real_extract(self, url):
            if failure == 'country':
                self.raise_geo_restricted('The uploader has not made this video available in your country',
                                          countries=['DE'], metadata_available=True)
            if failure in ('network', 'HTTP 429'):
                try:
                    raise (TransportError('timed out') if failure == 'network' else
                           HTTPError(Response(io.BytesIO(), url, {}, status=429)))
                except (TransportError, HTTPError) as exc:
                    raise ExtractorError(f'Unable to download API page: {exc}', cause=exc) from exc
            self.raise_no_formats(failure, expected=True)

    def extract(identifier, options):
        if identifier.endswith(SECOND):
            return any_song(identifier, options)
        client = yt_dlp.YoutubeDL({'quiet': True, 'logger': QuietLogger()}, auto_init=False)
        client.add_info_extractor(SongIE())
        with pytest.raises(yt_dlp.utils.DownloadError) as caught:
            client.extract_info(identifier, download=False)
        raise caught.value
    calls = []
    client = host(tmp_path, stand_in_relay(calls), Mock(side_effect=extract), downloader=download)
    response = ask(client)
    assert response.status_code == status and len(calls) == asked
    assert response.headers.get('x-gene-refusal') == ('unsupported' if status == 422 else None)
    assert ask(client, '/prepare', SECOND).status_code == 200
    assert (len(calls) == asked) == next_here


def test_no_second_download_starts_beside_a_dropped_one_and_the_relay_still_answers_in_time(tmp_path, monkeypatch):
    clock, calls, release, ended = Clock(monkeypatch), [], threading.Event(), threading.Event()
    def slow(identifier, options):
        if not options['js_runtimes']:
            raise youtube_says('unable to download video data: HTTP Error 403: Forbidden', expected=False)
        try:
            assert release.wait(10)
            return any_song(identifier, options)
        finally:
            ended.set()
    extraction = Mock(side_effect=slow)
    client = host(tmp_path, stand_in_relay(calls), extraction, downloader=download,
                  limits={'download': (0.3, 3), 'load': (0.3, 3)})
    try:
        assert ask(client).status_code == 200
        clock.shift = 121
        started = time.monotonic()
        assert ask(client, '/prepare', SECOND).status_code == 200
        assert 0.25 < time.monotonic() - started < 2
        assert calls == [('/transfer', ID), ('/transfer', SECOND)] and ways(extraction) == ['fast', 'deno', 'fast']
    finally:
        release.set()
    assert ended.wait(5)
    clock.shift = 242
    assert ask(client, '/prepare', 'cBcDeFgH123').status_code == 200
    # The worker is free again, and the try that only waited in line never ran.
    assert [call.args[0][-11:] for call in extraction.call_args_list if call.args[1]['js_runtimes']] == [
        ID, 'cBcDeFgH123'] and len(calls) == 2


WARNING = f'[youtube] {ID}: Unable to download API page: HTTP Error 429: Too Many Requests (caused by <HTTPError 429>)'


@pytest.mark.parametrize('failure', [
    youtube_says('Failed to extract any player response', expected=False),
    youtube_says('All player responses are invalid. Your IP is likely being blocked by Youtube')], ids=['429', 'IP'])
@pytest.mark.parametrize('route,tried', [('/prepare', ['fast']), ('/prepare', ['fast', 'deno']), ('/load', ['fast'])])
def test_a_block_yt_dlp_only_warns_of_goes_straight_to_the_relay(tmp_path, monkeypatch, caplog, capfd, failure, route, tried):
    clock, calls = Clock(monkeypatch), []
    def extract(identifier, options):
        if len(tried) == 2 and not options['js_runtimes']:
            raise youtube_says('unable to download video data: HTTP Error 403: Forbidden', expected=False)
        if 'Failed' in str(failure):
            options['logger'].warning(WARNING)
        raise failure
    extraction = Mock(side_effect=extract)
    client = host(tmp_path, stand_in_relay(calls), extraction, downloader=download)
    assert ask(client, route).status_code == 200
    assert ways(extraction) == tried and len(calls) == 1
    clock.shift = 1795
    assert ask(client, '/prepare', SECOND).status_code == 200 and ask(client, '/load', 'ytsearch:music').status_code == 200
    assert ways(extraction) == tried and len(calls) == 3
    clock.shift = 1801
    extraction.side_effect = any_song
    assert ask(client, '/prepare', 'cBcDeFgH123').status_code == 200 and len(calls) == 3
    output = capfd.readouterr()
    assert '429' not in caplog.text + output.out + output.err


def test_a_429_warning_counts_only_for_its_own_try_and_only_if_that_fails(tmp_path, monkeypatch):
    clock, calls, warned, failed = Clock(monkeypatch), [], threading.Event(), threading.Event()
    def extract(identifier, options):
        if identifier.endswith(ID):  # A search that runs meanwhile fails for another reason.
            options['logger'].warning(WARNING)
            warned.set()
            assert failed.wait(5)
            return any_song(identifier, options)
        if identifier.startswith('ytsearch'):
            assert warned.wait(5)
            raise youtube_says('Unable to download API page: timed out', expected=False)
        return any_song(identifier, options)
    extraction = Mock(side_effect=extract)
    client = host(tmp_path, stand_in_relay(calls), extraction, downloader=download)
    with ThreadPoolExecutor(1) as pool:
        song = pool.submit(ask, client)
        try:
            assert ask(client, '/load', 'ytsearch:music').status_code == 200 and calls == [('/load', 'ytsearch:music')]
        finally:
            failed.set()
        assert song.result().status_code == 200
    clock.shift = 121  # The search's two minutes, not half an hour.
    assert ask(client, '/prepare', SECOND).status_code == 200 and len(calls) == 1


@pytest.mark.parametrize('block', ['player 429', 'every 429', 'other video'])
@pytest.mark.parametrize('route', ['/prepare', '/load'])
def test_the_installed_youtube_extractor_reports_a_block_in_a_way_that_is_read(tmp_path, monkeypatch, block, route):
    yt_dlp = pytest.importorskip('yt_dlp')
    from yt_dlp.networking import Response
    from yt_dlp.networking.exceptions import HTTPError

    def urlopen(self, request):  # Every request of yt-dlp ends here; none reaches the network.
        url = request if isinstance(request, str) else request.url
        api = '/youtubei/' in url
        status = 429 if block == 'every 429' or block == 'player 429' and api else 200
        player = {'playabilityStatus': {'status': 'OK'}, 'videoDetails': {'videoId': SECOND, 'title': 'Another'}}
        response = Response(io.BytesIO(json.dumps(player if '/player' in url else {'contents': {}}).encode() if api
                                       else b'<html></html>'), url, {'Content-Type': 'text/html'}, status=status)
        if status == 429:
            raise HTTPError(response)
        return response
    monkeypatch.setattr(yt_dlp.YoutubeDL, 'urlopen', urlopen)
    clock, calls = Clock(monkeypatch), []
    client = TestClient(create_app(TOKEN, cache_dir=tmp_path, relay_url='http://100.64.0.1:2334', relay_token='y' * 40,
                                   transport=httpx.MockTransport(stand_in_relay(calls))))
    assert ask(client, route).status_code == 200 and len(calls) == 1
    clock.shift = 1795
    monkeypatch.setattr(yt_dlp.YoutubeDL, 'urlopen', Mock(side_effect=AssertionError('a local try during the pause')))
    assert ask(client, route, SECOND).status_code == 200 and len(calls) == 2
    yt_dlp.YoutubeDL.urlopen.assert_not_called()


PLAYLIST = 'PLaBcDeFgH1234567'
VIDEOS = [ID, f'https://www.youtube.com/watch?v={ID}', f'https://youtube.com/watch?v={ID}&t=30',
          f'https://m.youtube.com/watch?v={ID}', f'https://music.youtube.com/watch?v={ID}&si=x',
          f'https://www.youtube.com/watch?v={ID}&list={PLAYLIST}&index=2', f'https://youtu.be/{ID}',
          f'https://youtu.be/{ID}?list={PLAYLIST}', f'https://www.youtube.com/shorts/{ID}',
          f'https://www.youtube.com/live/{ID}?feature=share']
SEARCHES = ['ytsearch:some song', 'ytmsearch:some song', f'ytsearch:https://youtu.be/{ID}', 'ytsearch:ytsearch3:a\nb']
PLAYLISTS = [f'https://{host}/playlist?list={name}' for host in ('www.youtube.com', 'music.youtube.com')
             for name in (PLAYLIST, 'RDCLAK5uy_aBcDeFgH', 'OLAK5uy_aBcDeFgH', 'UUaBcDeFgH123', 'watch_popup', '-_aBcDeFgH')]


@pytest.fixture(scope='module')
def every_reader():
    return pytest.importorskip('yt_dlp').YoutubeDL({'quiet': True})


@pytest.fixture
def youtube(monkeypatch):
    """The installed yt-dlp with stand-ins for what its YouTube readers fetch. Records the readers asked."""
    yt_dlp = pytest.importorskip('yt_dlp')
    from yt_dlp.extractor.youtube import YoutubeIE, YoutubeSearchIE, YoutubeTabIE
    from yt_dlp.networking import Response
    asked, clients, init = [], [], yt_dlp.YoutubeDL.__init__

    def reader(answer):
        def extract(self, url):
            asked.append((self.ie_key(), url))
            return answer(self, url)
        return extract

    def video(self, url):
        if len(asked) == 1:  # As for a film that only has a trailer: handed on to the same reader.
            return self.url_result(ID, 'Youtube', ID)
        return {'id': ID, 'title': 'Song', 'uploader': 'Artist', 'duration': 174, 'ext': 'webm', 'vcodec': 'none',
                'acodec': 'opus', 'url': 'https://rr1.googlevideo.com/audio'}

    def playlist(self, url):
        if len(asked) == 1:  # As for a regional redirect, and then for a list of which only one video is shown.
            return self.url_result(url, 'YoutubeTab')
        return self.url_result(f'https://www.youtube.com/watch?v={ID}', 'Youtube', ID)
    monkeypatch.setattr(YoutubeIE, '_real_extract', reader(video))
    monkeypatch.setattr(YoutubeTabIE, '_real_extract', reader(playlist))
    monkeypatch.setattr(YoutubeSearchIE, '_real_extract', reader(lambda self, url: self.playlist_result([
        self.url_result(f'https://www.youtube.com/watch?v={ID}', 'Youtube', ID, 'Song'),
        self.url_result(f'https://www.youtube.com/playlist?list={PLAYLIST}', 'YoutubePlaylist')])))
    for one in (YoutubeIE, YoutubeTabIE, YoutubeSearchIE):
        monkeypatch.setattr(one, '_real_initialize', lambda self: None)
    monkeypatch.setattr(yt_dlp.YoutubeDL, '__init__', lambda self, *args, **kwargs: (
        clients.append(self), init(self, *args, **kwargs))[1])
    monkeypatch.setattr(yt_dlp.YoutubeDL, 'urlopen', lambda self, request: Response(
        io.BytesIO(b'complete audio'), request.url, {'Content-Length': '14'}))
    return asked, clients


@pytest.mark.parametrize('given,readers', [(given, readers) for shapes, readers in (
    (VIDEOS, ['Youtube', 'Youtube']), (PLAYLISTS, ['YoutubeTab', 'YoutubeTab', 'Youtube']),
    (SEARCHES, ['YoutubeSearch'])) for given in shapes])
def test_each_accepted_link_gets_the_reader_the_full_list_gives_it(tmp_path, every_reader, youtube, given, readers):
    asked, clients = youtube
    url = canonical_query(given)[0]
    assert next(key for key, one in every_reader._ies.items() if one.suitable(url)) == readers[0]
    answer = ask(TestClient(create_app(TOKEN, cache_dir=tmp_path)), '/load', given)
    assert answer.status_code == 200 and [row['identifier'] for row in answer.json()['tracks']] == [ID]
    assert [key for key, _ in asked] == readers and asked[0][1] == url
    assert len(clients) == 1 and len(clients[0]._ies) < 10


def test_a_song_is_downloaded_without_any_reader(tmp_path, youtube):
    asked, clients = youtube
    assert ask(TestClient(create_app(TOKEN, cache_dir=tmp_path))).status_code == 200
    assert [path.read_bytes() for path in tmp_path.glob(ID + '*.webm')] == [b'complete audio']
    assert [key for key, _ in asked] == ['Youtube', 'Youtube']
    assert len(clients) == 2 and not clients[1]._ies


@pytest.mark.parametrize('given', [
    'https://vimeo.com/76979871', 'https://soundcloud.com/a/b', 'https://www.youtube.com/@artist', 'scsearch:song',
    f'http://www.youtube.com/watch?v={ID}', 'https://www.youtube.com/playlist?list=short', 'https://youtu.be/', 'song'])
def test_an_unsupported_link_never_reaches_a_reader(tmp_path, youtube, given):
    asked, clients = youtube
    assert ask(TestClient(create_app(TOKEN, cache_dir=tmp_path)), '/load', given).status_code == 400
    assert not asked and not clients


@pytest.mark.parametrize('route,shortest', [('/prepare', 1), ('/load', 0.3)])
def test_local_tries_stay_inside_the_limit_of_their_own_kind(tmp_path, route, shortest):
    release, calls = threading.Event(), []
    def hang(*args):
        assert release.wait(10)
        raise ConnectionError('late')
    client = host(tmp_path, stand_in_relay(calls), Mock(side_effect=hang),
                  limits={'fast': 0.8, 'download': (1, 5), 'load': (0.3, 5)})
    try:
        started = time.monotonic()
        assert ask(client, route).status_code == 200 and len(calls) == 1
        # The fast try's time counts inside the limit for both ways, and a lookup has its own.
        assert shortest - 0.05 < time.monotonic() - started < shortest + 0.5
    finally:
        release.set()


@pytest.mark.parametrize('route,total', [('/prepare', 0.4), ('/load', 0.8)])
def test_the_relay_is_not_asked_when_no_time_is_left(tmp_path, route, total):
    release, calls = threading.Event(), []
    def hang(*args):
        assert release.wait(10)
        raise ConnectionError('late')
    client = host(tmp_path, stand_in_relay(calls), Mock(side_effect=hang),
                  limits={'download': (5, 0.4), 'load': (5, 0.8)})
    try:
        started = time.monotonic()
        assert ask(client, route).status_code == 502
        assert total - 0.05 < time.monotonic() - started < total + 0.35
        time.sleep(0.1)
        assert not calls
    finally:
        release.set()


def test_a_later_shorter_pause_does_not_shorten_the_long_one(tmp_path, monkeypatch):
    clock, calls, entered, blocked = Clock(monkeypatch), [], threading.Event(), threading.Event()
    def extract(identifier, options):
        if identifier.endswith('slow'):
            entered.set()
            assert blocked.wait(5)
            raise youtube_says('Unable to download API page: timed out', expected=False)
        raise youtube_says('Sign in to confirm you’re not a bot')
    extraction = Mock(side_effect=extract)
    client = host(tmp_path, stand_in_relay(calls), extraction, downloader=download)
    with ThreadPoolExecutor(1) as pool:
        slow = pool.submit(ask, client, '/load', 'ytsearch:slow')
        try:
            assert entered.wait(5)
            assert ask(client, '/load', 'ytsearch:music').status_code == 200
        finally:
            blocked.set()
        assert slow.result().status_code == 200 and extraction.call_count == 2
    clock.shift = 1795
    assert ask(client).status_code == 200
    assert extraction.call_count == 2 and len(calls) == 3


@pytest.mark.parametrize('relay_only', [True, False])
def test_lookups_keep_deno_on_the_relay_and_without_one(tmp_path, relay_only):
    extraction = extractor()
    client = TestClient(create_app(TOKEN, extraction, cache_dir=tmp_path, relay_only=relay_only))
    assert ask(client, '/load').status_code == 200 and ways(extraction) == ['deno']


def test_a_relay_that_is_switched_off_is_given_up_quickly(tmp_path):
    timeouts = {}
    def off(request):
        timeouts[request.url.path] = request.extensions['timeout']
        raise httpx.ConnectTimeout('off')
    client = host(tmp_path, off)
    for route in ('/prepare', '/load'):
        assert ask(client, route).status_code == 502
    assert set(timeouts) == {'/transfer', '/load'}  # Its transfers may still take their time.
    assert all((limit['connect'], limit['read']) == (5, 90) for limit in timeouts.values())


def test_a_busy_resolver_asks_the_relay_and_pauses_nothing(tmp_path):
    calls, release, entered = [], threading.Event(), threading.Semaphore(0)
    def lookup(identifier, options):
        if identifier.startswith('ytsearch'):
            entered.release()
            assert release.wait(10)
            return {'_type': 'playlist', 'entries': []}
        return any_song(identifier, options)
    client = host(tmp_path, stand_in_relay(calls), Mock(side_effect=lookup), downloader=download)
    with ThreadPoolExecutor(2) as pool:
        searches = [pool.submit(ask, client, '/load', 'ytsearch:music') for _ in range(2)]
        try:
            assert entered.acquire(timeout=5) and entered.acquire(timeout=5)
            assert ask(client).status_code == 200 and calls == [('/transfer', ID)]
        finally:
            release.set()
        assert all(search.result().status_code == 200 for search in searches)
    assert ask(client, '/prepare', SECOND).status_code == 200 and len(calls) == 1


def test_a_hanging_local_try_is_dropped_and_changes_nothing_when_it_finishes_late(tmp_path):
    calls, release, done = [], threading.Event(), threading.Semaphore(0)
    def slow(result, folder, maximum):
        try:
            assert release.wait(10)
            return download(result, folder, maximum)
        finally:
            done.release()
    client = host(tmp_path, stand_in_relay(calls), Mock(side_effect=any_song), downloader=slow,
                  limits={'download': (0.3, 5), 'load': (0.3, 5)})
    try:
        started = time.monotonic()
        path = Path(ask(client, '/resolve').json()['path'])
        assert time.monotonic() - started < 2 and calls == [('/transfer', ID)]
    finally:
        release.set()
    assert done.acquire(timeout=5) and done.acquire(timeout=5)  # The fast try and the one with Deno.
    time.sleep(0.1)
    assert path.read_bytes() == b'relay audio!!!'
    assert ask(client, '/load').json()['tracks'][0]['title'] == 'From the relay'
    assert ask(client).status_code == 200 and len(calls) == 1
    assert json.loads((tmp_path / (ID + '.json')).read_text())['title'] == 'From the relay'
    assert not list(tmp_path.glob('download-*'))


def test_a_local_file_that_arrives_during_the_relays_transfer_does_not_collide(tmp_path):
    transferring, finished = threading.Event(), threading.Semaphore(0)
    def late(result, folder, maximum):
        assert transferring.wait(5)
        try:
            return download(result, folder, maximum)
        finally:
            finished.release()
    answer = stand_in_relay([])
    def handler(request):
        transferring.set()
        assert finished.acquire(timeout=5) and finished.acquire(timeout=5)
        return answer(request)
    client = host(tmp_path, handler, Mock(side_effect=any_song), downloader=late,
                  limits={'download': (0.3, 5), 'load': (0.3, 5)})
    assert Path(ask(client, '/resolve').json()['path']).read_bytes() == b'relay audio!!!'


def test_a_try_dropped_before_its_download_starts_none(tmp_path):
    release, returned = threading.Event(), threading.Semaphore(0)
    def slow(identifier, options):
        assert release.wait(10)
        returned.release()
        return any_song(identifier, options)
    downloader = Mock(side_effect=download)
    client = host(tmp_path, stand_in_relay([]), Mock(side_effect=slow), downloader=downloader,
                  limits={'download': (0.2, 5), 'load': (0.2, 5)})
    try:
        assert ask(client).status_code == 200
    finally:
        release.set()
    assert returned.acquire(timeout=5) and returned.acquire(timeout=5)
    time.sleep(0.1)
    downloader.assert_not_called()


def test_files_a_dropped_try_still_writes_do_not_fail_a_good_request(tmp_path, monkeypatch):
    import shutil
    def busy(folder, limit):
        path = write_track(folder, limit)
        (folder / 'local').mkdir()
        return path
    remove = shutil._rmtree_safe_fd if shutil._use_fd_functions else None
    if not remove:
        pytest.skip('needs directory file descriptors')
    def refill(topfd, path, onerror):
        # The dropped try adds a file after the folder was listed and before it is removed.
        remove(topfd, path, onerror)
        (Path(path) / 'late.part').write_bytes(b'x')
    monkeypatch.setattr(shutil, '_rmtree_safe_fd', refill)
    cache = MediaCache(tmp_path, track_bytes=20)
    assert cache.get(ID, busy).read_bytes() == b'x' * 20


def test_a_file_that_vanishes_while_the_cache_is_measured_does_not_fail_the_request(tmp_path, monkeypatch):
    cache, vanished, real = MediaCache(tmp_path, track_bytes=20), [], Path.is_file
    part = tmp_path / 'download-dropped' / 'audio.part'
    part.parent.mkdir()
    part.write_bytes(b'x')
    def is_file(path):
        answer = real(path)
        if path == part and answer:
            part.unlink()
            vanished.append(path)
        return answer
    monkeypatch.setattr(Path, 'is_file', is_file)
    assert cache.get(ID, write_track).exists() and vanished


def test_the_whole_answer_has_a_limit_the_lock_is_free_again_and_red_gets_its_fixed_line(tmp_path):
    release, seen, events = threading.Event(), {}, []
    def hang(*args):
        assert release.wait(20)
        raise ConnectionError('late')
    extraction = Mock(side_effect=hang)
    app = host(tmp_path, hang, extraction, limits={'download': (0.8, 1.2), 'load': (0.2, 0.6)}).app

    class Transport(httpx.ASGITransport):
        async def handle_async_request(self, request):
            seen.update(request.extensions['timeout'])
            return await super().handle_async_request(request)

    class Node:
        send = no_stop_play = AsyncMock()
        def event_handler(self, op, event, data):
            events.append(data['exception']['message'])
    AudioPreparation('http://gene-audio:2334', TOKEN, 123, transport=Transport(app=app)).install(
        Node, type('Player', (), {'skip': AsyncMock()}))
    try:
        started = time.monotonic()
        asyncio.run(Node().no_stop_play(123, SimpleNamespace(uri=ROW['uri'])))
        assert 1.1 < time.monotonic() - started < 1.7  # The relay got only what the local try left.
        assert events == [FAILED] and ways(extraction) == ['fast', 'deno']
        # Red's client waits longer than the resolver ever takes; the audio node waits 60 s for a lookup.
        assert LIMITS['fast'] < LIMITS['download'][0] < LIMITS['download'][1] < seen['read']
        assert LIMITS['load'][0] < LIMITS['load'][1] < 60
        started = time.monotonic()
        response = ask(TestClient(app), '/load', 'ytsearch:music')
        assert response.status_code == 502 and time.monotonic() - started < 2
        assert not list(tmp_path.glob('download-*'))
        started = time.monotonic()
        assert ask(TestClient(app)).status_code == 502  # The lock is free: this one gets its own limit.
        assert 1.1 < time.monotonic() - started < 1.7
    finally:
        release.set()


@pytest.mark.parametrize('lock_free_after', [None, 1])
def test_waiting_for_the_lock_counts_against_the_limit(tmp_path, lock_free_after):
    held, release, end = threading.Event(), threading.Event(), threading.Event()
    def hang(*args):
        assert end.wait(10)
        raise ConnectionError('late')
    client = host(tmp_path, hang, Mock(side_effect=hang), downloader=download,
                  limits={'download': (5, 1.5), 'load': (5, 1.5)})
    cache = next(cell.cell_contents for route in client.app.routes if route.path == '/release'
                 for cell in route.endpoint.__closure__ if isinstance(cell.cell_contents, MediaCache))
    def hold():
        with cache.lock:
            held.set()
            release.wait(lock_free_after or 10)
    with ThreadPoolExecutor(1) as pool:
        pool.submit(hold)
        try:
            assert held.wait(5)
            started = time.monotonic()
            assert ask(client).status_code == 502
            assert 1.4 < time.monotonic() - started < 2.1
        finally:
            release.set()
            end.set()
    assert cache.lock.acquire(timeout=1)
    cache.lock.release()


def test_a_call_still_in_line_when_its_request_gives_up_is_never_made(tmp_path):
    release, asked = threading.Event(), []
    def hang(request):
        asked.append(json.loads(request.content)['identifier'])
        assert release.wait(10)
        return httpx.Response(200, json={'tracks': []})
    client = host(tmp_path, hang, limits={'download': (0.5, 1), 'load': (0.5, 1)})
    with ThreadPoolExecutor(8) as pool:
        first = [pool.submit(ask, client, '/load', f'ytsearch:{number}') for number in range(8)]
        try:
            assert all(answer.result().status_code == 502 for answer in first)
            assert ask(client, '/load', 'ytsearch:last').status_code == 502
        finally:
            release.set()
    time.sleep(0.2)
    assert len(asked) == 8 and 'ytsearch:last' not in asked


def without_deno(failure):
    """An extractor whose fast way fails like this, while the way with Deno works."""
    def extract(identifier, options):
        if options['js_runtimes']:
            return any_song(identifier, options)
        if isinstance(failure, dict):
            return {**any_song(identifier, options), **failure}
        raise failure
    return Mock(side_effect=extract)


@pytest.mark.parametrize('failure', [
    youtube_says('unable to download video data: HTTP Error 403: Forbidden', expected=False),
    youtube_says('Video unavailable'), youtube_says('Requested format is not available. Use --list-formats'),
    {'url': 'https://example.com/audio'}, {'url': None, 'duration': None}, {'protocol': 'm3u8_native'}, {'duration': None},
    {'id': SECOND}], ids=['403', 'unavailable', 'no-audio-format', 'other-host', 'nothing', 'hls', 'no-duration', 'other-song'])
def test_a_song_the_fast_way_cannot_get_comes_with_deno_and_pauses_nothing(tmp_path, failure):
    calls, extraction = [], without_deno(failure)
    client = host(tmp_path, stand_in_relay(calls), extraction, downloader=download)
    assert Path(ask(client, '/resolve').json()['path']).read_bytes() == b'complete audio'
    assert ways(extraction) == ['fast', 'deno'] and not calls
    extraction.side_effect = any_song
    assert ask(client, '/prepare', SECOND).status_code == 200
    assert ways(extraction) == ['fast', 'deno', 'fast'] and not calls


def test_the_fast_way_is_tried_only_once(tmp_path):
    folders = []
    def broken(result, folder, maximum):
        folders.append(folder.name)
        raise ConnectionError('reset')
    client = host(tmp_path, stand_in_relay([]), Mock(side_effect=any_song), downloader=broken)
    assert ask(client).status_code == 200 and folders == ['fast', 'deno', 'deno']


def test_a_hanging_fast_try_is_dropped_and_deno_starts_at_once(tmp_path):
    calls, release, done = [], threading.Event(), threading.Event()
    def slow(result, folder, maximum):
        if folder.name == 'fast':
            assert release.wait(10)
            done.set()
        (folder / 'audio.webm').write_bytes(folder.name.encode())
        return folder / 'audio.webm'
    client = host(tmp_path, stand_in_relay(calls), Mock(side_effect=any_song), downloader=slow,
                  limits={'fast': 0.3, 'download': (5, 6), 'load': (5, 6)})
    try:
        started = time.monotonic()
        path = Path(ask(client, '/resolve').json()['path'])
        assert 0.25 < time.monotonic() - started < 2 and not calls
    finally:
        release.set()
    assert done.wait(5)
    time.sleep(0.1)
    assert path.read_bytes() == b'deno' and LIMITS['fast'] == 10


@pytest.mark.parametrize('short,delivers', [(['fast'], 'deno'), (['fast', 'deno'], 'relay')])
def test_a_file_shorter_than_announced_is_not_published(tmp_path, short, delivers):
    def cut(result, folder, maximum):
        path = download(result, folder, maximum)
        if folder.name in short:
            path.write_bytes(b'complete')
        return path
    calls, extraction = [], Mock(side_effect=lambda *a: {**any_song(*a), 'filesize': len(b'complete audio')})
    client = host(tmp_path, stand_in_relay(calls), extraction, downloader=cut)
    content = Path(ask(client, '/resolve').json()['path']).read_bytes()
    assert content == (b'relay audio!!!' if delivers == 'relay' else b'complete audio')
    assert ways(extraction) == ['fast', 'deno'] and len(calls) == (delivers == 'relay')


@pytest.mark.parametrize('way', ['fast', 'deno', 'relay'])
def test_one_log_line_names_the_way_under_the_services_own_settings(tmp_path, way):
    script = '''
import sys
import uvicorn
from fastapi.testclient import TestClient
from gene import audio_resolver
from tests import test_audio_handoff as t
way, folder = sys.argv[1:]
def extract(identifier, options):
    if way == 'relay' or way == 'deno' and not options['js_runtimes']:
        raise t.youtube_says('Video unavailable')
    return {**t.any_song(identifier, options), 'title': 'Hidden title'}
create = audio_resolver.create_app
audio_resolver.create_app = lambda **options: create(t.TOKEN, extract, **{**options, 'cache_dir': folder,
    'downloader': t.download, 'relay_url': 'http://100.64.0.1:2334', 'relay_token': 'y' * 40,
    'transport': t.httpx.MockTransport(t.stand_in_relay([]))})
uvicorn.Server.run = lambda server: print(t.ask(TestClient(server.config.app)).status_code)
audio_resolver.main()
'''
    root = Path(__file__).resolve().parents[1]
    env = {key: value for key, value in os.environ.items() if not key.startswith('GENE_')}
    result = subprocess.run([sys.executable, '-W', 'ignore', '-c', script, way, str(tmp_path)], cwd=root, text=True,
                            capture_output=True, timeout=60, env={**env, 'GENE_AUDIO_RESERVE_BYTES': '0',
                                                                  'PYTHONPATH': f'{root / "src"}:{root}'})
    assert (result.stdout, result.stderr) == ('200\n', f'Song fetched: {way}\n')


def bad_file(kind, folder):
    path = folder / {'incomplete': 'audio.webm.part', 'wrong_type': 'audio.html'}.get(kind, 'audio.webm')
    path.write_bytes(b'' if kind == 'empty' else b'bad')
    if kind == 'oversized':
        os.truncate(path, 64 * 1024**2 + 1)
    elif kind == 'outside':
        path = path.replace(folder.parent / 'outside.webm')
    elif kind == 'link':
        path = folder / 'link.webm'
        path.symlink_to('/etc/hostname')
    elif kind == 'missing':
        path.unlink()
    return path


@pytest.mark.parametrize('kind', ['incomplete', 'wrong_type', 'empty', 'oversized', 'outside', 'link', 'missing', 'other_song'])
@pytest.mark.parametrize('relay_works', [True, False])
def test_a_bad_local_file_is_never_published(tmp_path, kind, relay_works):
    def broken(result, folder, maximum):
        return bad_file(kind, folder) if kind != 'other_song' else download(result, folder, maximum)
    calls = []
    client = host(tmp_path, stand_in_relay(calls) if relay_works else lambda r: httpx.Response(502),
                  extractor() if kind != 'other_song' else Mock(return_value={**extractor()(), 'id': SECOND}),
                  downloader=broken)
    response = ask(client, '/resolve')
    if relay_works:
        assert Path(response.json()['path']).read_bytes() == b'relay audio!!!' and len(calls) == 1
    else:
        assert response.status_code == 502 and not list(tmp_path.iterdir())


def test_metadata_answers_while_a_download_holds_the_lock(tmp_path):
    cache, release, entered = MediaCache(tmp_path, track_bytes=20), threading.Event(), threading.Event()
    cache.get(ID, write_track)
    cache.save_metadata(ID, ROW)
    def slow(folder, limit):
        entered.set()
        assert release.wait(10)
        return write_track(folder, limit)
    with ThreadPoolExecutor(2) as pool:
        running = pool.submit(cache.get, SECOND, slow)
        try:
            assert entered.wait(5)
            assert pool.submit(cache.metadata, ID).result(2) == ROW
            assert pool.submit(cache.metadata, SECOND).result(2) is None
        finally:
            release.set()
        running.result()


def test_metadata_whose_file_vanishes_meanwhile_is_not_cached(tmp_path, monkeypatch):
    cache = MediaCache(tmp_path, track_bytes=20)
    path = cache.get(ID, write_track)
    cache.save_metadata(ID, ROW)
    real = cache._files
    def files():
        found = real()
        cache._remove(path)
        return found
    monkeypatch.setattr(cache, '_files', files)
    assert cache.metadata(ID) is None


PROXY = 'http://192.0.2.1:2336'
BLOCK, NETWORK = 'Sign in to confirm you’re not a bot', 'Unable to connect to proxy: Connection refused'


def tries(extraction):
    """The way and connection of each local try, in order."""
    assert {call.args[1].get('proxy') for call in extraction.call_args_list} <= {None, PROXY}
    return [way + ' IPv6' * ('proxy' in call.args[1])
            for way, call in zip(ways(extraction), extraction.call_args_list, strict=True)]


def failing(ipv6=None, ipv4=None):
    """An extractor whose connections fail with these words, or work."""
    def extract(identifier, options):
        reason = ipv6 if 'proxy' in options else ipv4
        if reason:
            raise youtube_says(reason, expected='Unable' not in reason)
        return any_song(identifier, options)
    return extract


def failure_lines(caplog):
    return [record.getMessage() for record in caplog.records if ' failed: ' in record.getMessage()]


@pytest.fixture
def library(monkeypatch):
    """A stand-in for yt-dlp itself, which records the options of every extraction and download."""
    used = []

    class YoutubeDL:
        refuse_fast = False

        def __init__(self, options, auto_init):
            self.options = options

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def add_info_extractor(self, reader):
            pass

        def extract_info(self, url, download):
            used.append(('extract', self.options))
            if self.refuse_fast and not self.options['js_runtimes']:
                raise youtube_says('Requested format is not available')
            return any_song(url, self.options)

        def process_info(self, result):
            used.append(('download', self.options))
            Path(self.prepare_filename(result)).write_bytes(b'complete audio')

        def prepare_filename(self, result):
            return self.options['outtmpl'] % {'ext': 'webm'}
    monkeypatch.setitem(sys.modules, 'yt_dlp', SimpleNamespace(YoutubeDL=YoutubeDL))
    monkeypatch.setitem(sys.modules, 'yt_dlp.extractor', SimpleNamespace(get_info_extractor=lambda name: name))
    return YoutubeDL, used


def library_host(tmp_path, calls, **kwargs):
    return TestClient(create_app(TOKEN, cache_dir=tmp_path, relay_url='http://100.64.0.1:2334', relay_token='y' * 40,
                                 transport=httpx.MockTransport(stand_in_relay(calls)), **kwargs))


@pytest.mark.parametrize('refuse_fast', [False, True])
@pytest.mark.parametrize('proxy', [PROXY, None])
def test_the_download_takes_the_same_connection_as_its_extraction(tmp_path, caplog, library, refuse_fast, proxy):
    (youtube_dl, used), calls = library, []
    youtube_dl.refuse_fast = refuse_fast
    client = library_host(tmp_path, calls, song_proxy=proxy)
    assert Path(ask(client, '/resolve').json()['path']).read_bytes() == b'complete audio' and not calls
    assert [kind for kind, _ in used] == ['extract'] * (1 + refuse_fast) + ['download']
    if proxy:
        assert all(options['proxy'] == PROXY for _, options in used)
    else:
        assert all('proxy' not in options for _, options in used)
    assert f'Song fetched: {"deno" if refuse_fast else "fast"}{" IPv6" if proxy else ""}' in caplog.messages


@pytest.mark.parametrize('route,way', [('/prepare', 'fast'), ('/load', 'lookup')])
def test_when_ipv6_works_nothing_else_is_asked(tmp_path, caplog, route, way):
    calls, extraction = [], Mock(side_effect=any_song)
    client = host(tmp_path, stand_in_relay(calls), extraction, downloader=download, song_proxy=PROXY)
    assert ask(client, route).status_code == 200
    assert tries(extraction) == ['fast IPv6'] and not calls and not failure_lines(caplog)
    assert ('Song fetched: fast IPv6' in caplog.messages) == (way == 'fast')


@pytest.mark.parametrize('reason,pause', [(BLOCK, 1800), (NETWORK, 120)])
@pytest.mark.parametrize('route', ['/prepare', '/load'])
def test_after_a_failure_over_ipv6_ipv4_delivers_and_only_ipv6_pauses(tmp_path, monkeypatch, caplog, reason, pause, route):
    clock, calls = Clock(monkeypatch), []
    extraction = Mock(side_effect=failing(ipv6=reason))
    client = host(tmp_path, stand_in_relay(calls), extraction, downloader=download, song_proxy=PROXY)
    assert ask(client, route).status_code == 200
    first = ['fast IPv6', 'deno IPv6'] if route == '/prepare' and pause == 120 else ['fast IPv6']
    assert tries(extraction) == [*first, 'fast']
    clock.shift = pause - 5
    assert ask(client, '/prepare', SECOND).status_code == 200
    assert ask(client, '/load', 'ytsearch:music').status_code == 200
    assert tries(extraction) == [*first, 'fast', 'fast', 'fast']  # Both start at IPv4.
    clock.shift = pause + 1
    extraction.side_effect = any_song
    assert ask(client, '/prepare', 'cBcDeFgH123').status_code == 200
    assert tries(extraction)[-1] == 'fast IPv6' and not calls and not failure_lines(caplog)


@pytest.mark.parametrize('route', ['/prepare', '/load'])
def test_when_both_connections_are_blocked_the_relay_answers(tmp_path, route):
    calls, extraction = [], Mock(side_effect=failing(BLOCK, BLOCK))
    client = host(tmp_path, stand_in_relay(calls), extraction, downloader=download, song_proxy=PROXY)
    assert ask(client, route).status_code == 200
    assert tries(extraction) == ['fast IPv6', 'fast'] and len(calls) == 1
    assert ask(client, route, SECOND).status_code == 200
    assert extraction.call_count == 2 and len(calls) == 2  # Both are paused.


@pytest.mark.parametrize('route', ['/prepare', '/load'])
def test_a_block_over_ipv4_leaves_ipv6_usable(tmp_path, monkeypatch, route):
    clock, calls = Clock(monkeypatch), []
    extraction = Mock(side_effect=failing(NETWORK, BLOCK))
    client = host(tmp_path, stand_in_relay(calls), extraction, downloader=download, song_proxy=PROXY)
    assert ask(client, route).status_code == 200 and len(calls) == 1
    clock.shift = 121  # IPv6's two minutes are over, IPv4's half hour is not.
    extraction.reset_mock()
    extraction.side_effect = failing(None, BLOCK)
    assert ask(client, route, SECOND).status_code == 200
    assert tries(extraction) == ['fast IPv6'] and len(calls) == 1
    extraction.side_effect = failing(NETWORK, BLOCK)
    assert ask(client, route, 'cBcDeFgH123').status_code == 200
    assert 'fast' not in tries(extraction) and len(calls) == 2


@pytest.mark.parametrize('route', ['/prepare', '/load'])
def test_youtubes_answer_about_the_song_goes_to_the_relay_without_ipv4(tmp_path, route):
    calls, extraction = [], Mock(side_effect=failing('Video unavailable'))
    client = host(tmp_path, stand_in_relay(calls), extraction, downloader=download, song_proxy=PROXY)
    first = ['fast IPv6', 'deno IPv6'] if route == '/prepare' else ['fast IPv6']
    assert ask(client, route).status_code == 200
    assert tries(extraction) == first and len(calls) == 1
    extraction.side_effect = any_song
    assert ask(client, route, SECOND).status_code == 200
    assert tries(extraction) == [*first, 'fast IPv6'] and len(calls) == 1  # Nothing is paused.


@pytest.mark.parametrize('route', ['/prepare', '/load'])
def test_a_refusal_over_ipv6_is_final_and_logs_no_failure(tmp_path, caplog, route):
    calls, extraction = [], Mock(side_effect=failing('Private video. Sign in'))
    client = host(tmp_path, stand_in_relay(calls), extraction, downloader=download, song_proxy=PROXY)
    response = ask(client, route)
    assert response.status_code == 422 and response.headers['x-gene-refusal'] == 'unsupported'
    assert tries(extraction) == ['fast IPv6'] and not calls and not failure_lines(caplog)


def test_a_refusal_by_the_relay_logs_no_failure(tmp_path, caplog):
    client = host(tmp_path, lambda r: httpx.Response(422, headers={'X-Gene-Refusal': 'too_long'}), song_proxy=PROXY)
    assert ask(client).status_code == 422 and not failure_lines(caplog)


@pytest.mark.parametrize('route,tried', [('/prepare', ['fast', 'deno']), ('/load', ['fast'])])
def test_without_the_setting_there_is_one_round_and_no_proxy(tmp_path, route, tried):
    calls, extraction = [], Mock(side_effect=failing(ipv4=NETWORK))
    client = host(tmp_path, stand_in_relay(calls), extraction, downloader=download)
    assert ask(client, route).status_code == 200
    assert tries(extraction) == tried and len(calls) == 1
    assert all('proxy' not in call.args[1] for call in extraction.call_args_list)


def test_the_relay_itself_ignores_the_setting(tmp_path):
    app = relay(tmp_path, song_proxy=PROXY)
    with TestClient(app) as client:
        assert ask(client, '/transfer').status_code == 200
    extraction = extractor()
    client = TestClient(create_app(TOKEN, extraction, cache_dir=tmp_path, relay_only=True, song_proxy=PROXY))
    assert ask(client, '/load').status_code == 200 and tries(extraction) == ['deno']


@pytest.mark.parametrize('value', [PROXY, '', None])
def test_the_service_passes_its_setting_on(monkeypatch, value):
    import uvicorn

    from gene import audio_resolver
    create = Mock()
    monkeypatch.setattr(audio_resolver, 'create_app', create)
    monkeypatch.setattr(uvicorn.Server, 'run', lambda server: None)
    monkeypatch.delenv('GENE_RELAY_ONLY', raising=False)
    monkeypatch.delenv('GENE_SONG_PROXY', raising=False)
    if value is not None:
        monkeypatch.setenv('GENE_SONG_PROXY', value)
    audio_resolver.main()
    assert create.call_args.kwargs['song_proxy'] == (value or None)


def unreachable(request):
    raise httpx.ConnectError('private failure at 100.64.0.1')


def too_slow(request):
    raise httpx.ReadTimeout('private failure at 100.64.0.1')


def broken_transfer(request):
    return httpx.Response(200, content=b'private failure')


@pytest.mark.parametrize('ipv6,ipv4,answer,song,search', [
    (BLOCK, BLOCK, lambda r: httpx.Response(502, text='private failure'),
     'fast IPv6 blocked, fast blocked, relay status 502', 'lookup IPv6 blocked, lookup blocked, relay status 502'),
    (NETWORK, BLOCK, unreachable, 'fast IPv6 error, deno IPv6 error, fast blocked, relay unreachable',
     'lookup IPv6 error, lookup blocked, relay unreachable'),
    ('Video unavailable', None, too_slow, 'fast IPv6 unavailable, deno IPv6 unavailable, relay timeout',
     'lookup IPv6 unavailable, relay timeout'),
    (BLOCK, NETWORK, broken_transfer, 'fast IPv6 blocked, fast error, deno error, relay error',
     'lookup IPv6 blocked, lookup error, relay error')], ids=['blocked', 'unreachable', 'unavailable', 'error'])
def test_one_line_says_why_a_request_failed_and_nothing_private(tmp_path, caplog, capfd, ipv6, ipv4, answer, song, search):
    for route, line in (('/prepare', 'Song failed: ' + song), ('/load', 'Search failed: ' + search)):
        caplog.clear()
        client = host(tmp_path / route[1:], answer, Mock(side_effect=failing(ipv6, ipv4)), downloader=download,
                      song_proxy=PROXY)
        assert ask(client, route).status_code == 502
        assert caplog.messages == [line] and caplog.records[0].levelname == 'WARNING'
        assert caplog.records[0].exc_info is None
    output = capfd.readouterr()
    for text in (ID, 'private', 'googlevideo', '192.0.2.1', '100.64', 'not a bot', 'Connection refused'):
        assert text not in caplog.text + output.out + output.err


def test_the_failure_line_names_pauses_and_works_without_ipv6(tmp_path, caplog):
    client = host(tmp_path / 'both', unreachable, Mock(side_effect=failing(BLOCK, BLOCK)), song_proxy=PROXY)
    single = host(tmp_path / 'one', unreachable, Mock(side_effect=failing(ipv4=BLOCK)))
    for one in (client, client, single, single):
        assert ask(one).status_code == 502
    assert caplog.messages == ['Song failed: fast IPv6 blocked, fast blocked, relay unreachable',
                               'Song failed: fast IPv6 paused, fast paused, relay unreachable',
                               'Song failed: fast blocked, relay unreachable', 'Song failed: fast paused, relay unreachable']


def test_a_busy_resolver_is_named_and_goes_to_the_relay_without_ipv4(tmp_path, caplog):
    release, entered = threading.Event(), threading.Semaphore(0)
    def lookup(identifier, options):
        entered.release()
        assert release.wait(10)
        return {'_type': 'playlist', 'entries': []}
    client = host(tmp_path, unreachable, Mock(side_effect=lookup), song_proxy=PROXY)
    with ThreadPoolExecutor(2) as pool:
        searches = [pool.submit(ask, client, '/load', 'ytsearch:music') for _ in range(2)]
        try:
            assert entered.acquire(timeout=5) and entered.acquire(timeout=5)
            assert ask(client).status_code == 502
        finally:
            release.set()
        assert all(search.result().status_code == 200 for search in searches)
    assert failure_lines(caplog) == ['Song failed: fast IPv6 busy, deno IPv6 busy, relay unreachable']


@pytest.mark.parametrize('route,line', [
    ('/prepare', 'Song failed: fast IPv6 timeout, deno IPv6 timeout, fast timeout, relay timeout'),
    ('/load', 'Search failed: lookup IPv6 timeout, lookup timeout, relay timeout')])
def test_both_rounds_share_the_limits_and_slow_ipv6_does_not_pause_ipv4(tmp_path, monkeypatch, caplog, route, line):
    clock, release = Clock(monkeypatch), threading.Event()
    def hang(*args):
        assert release.wait(10)
        raise ConnectionError('late')
    extraction = Mock(side_effect=hang)
    client = host(tmp_path, hang, extraction, downloader=download, song_proxy=PROXY,
                  limits={'download': (0.6, 1), 'load': (0.6, 1)})
    try:
        started = time.monotonic()
        assert ask(client, route).status_code == 502
        assert 0.95 < time.monotonic() - started < 1.6 and failure_lines(caplog) == [line]
        assert set(tries(extraction)) <= {'fast IPv6', 'deno IPv6'}  # No time was left to start IPv4.
    finally:
        release.set()
    time.sleep(0.1)
    extraction.reset_mock()
    extraction.side_effect = any_song
    clock.shift = 60
    assert ask(client, '/prepare', SECOND).status_code == 200 and tries(extraction) == ['fast']


def test_an_ipv4_try_cut_short_by_ipv6_pauses_nothing_but_a_full_one_does(tmp_path, caplog):
    release = threading.Event()
    def extract(identifier, options):
        if 'proxy' in options:
            time.sleep(0.1)
            raise youtube_says(BLOCK)
        assert release.wait(10)
        raise ConnectionError('late')
    client = host(tmp_path, unreachable, Mock(side_effect=extract), song_proxy=PROXY,
                  limits={'download': (0.4, 2), 'load': (0.4, 2)})
    try:
        for _ in range(2):
            assert ask(client, '/load', 'ytsearch:music').status_code == 502
        release.set()
        time.sleep(0.1)
        assert ask(client, '/load', 'ytsearch:music').status_code == 502
    finally:
        release.set()
    assert failure_lines(caplog) == ['Search failed: lookup IPv6 blocked, lookup timeout, relay unreachable',
                                     'Search failed: lookup IPv6 paused, lookup timeout, relay unreachable',
                                     'Search failed: lookup IPv6 paused, lookup paused, relay unreachable']


def test_a_request_that_only_waited_for_the_lock_says_so(tmp_path, caplog):
    extraction = Mock(side_effect=any_song)
    client = host(tmp_path, unreachable, extraction, song_proxy=PROXY, limits={'download': (0.2, 0.3), 'load': (0.2, 0.3)})
    cache = next(cell.cell_contents for route in client.app.routes if route.path == '/release'
                 for cell in route.endpoint.__closure__ if isinstance(cell.cell_contents, MediaCache))
    with cache.lock:
        assert ask(client).status_code == 502
    assert failure_lines(caplog) == ['Song failed: fast IPv6 timeout, fast timeout, relay timeout']
    extraction.assert_not_called()


class Stall:
    """Extractions that hang, like a connection that stalls, until they are released."""
    def __init__(self):
        self.release, self.ended = threading.Event(), threading.Semaphore(0)

    def __call__(self):
        try:
            assert self.release.wait(10)
            raise ConnectionError('late')
        finally:
            self.ended.release()

    def end(self):
        self.release.set()
        assert self.ended.acquire(timeout=5) and self.ended.acquire(timeout=5)
        time.sleep(0.1)  # The slots and the Deno worker are free again.


STALL_LIMITS = {'fast': 0.2, 'download': (0.5, 3), 'load': (0.5, 3)}


def test_dropped_ipv6_tries_that_still_run_do_not_pause_ipv4(tmp_path, caplog):
    stall = Stall()
    extraction = Mock(side_effect=lambda url, options: stall() if 'proxy' in options else any_song(url, options))
    client = host(tmp_path, unreachable, extraction, downloader=download, song_proxy=PROXY, limits=STALL_LIMITS)
    try:
        assert ask(client).status_code == 502
        assert ask(client, '/prepare', SECOND).status_code == 502  # Both slots and the Deno worker are taken.
        assert tries(extraction) == ['fast IPv6', 'deno IPv6']
    finally:
        stall.end()
    assert ask(client, '/prepare', 'cBcDeFgH123').status_code == 200
    assert tries(extraction) == ['fast IPv6', 'deno IPv6', 'fast']
    assert failure_lines(caplog) == [
        'Song failed: fast IPv6 timeout, deno IPv6 timeout, fast timeout, relay unreachable',
        'Song failed: fast IPv6 paused, fast busy, deno busy, relay unreachable']


def test_dropped_ipv4_tries_that_still_run_do_not_pause_ipv6(tmp_path, monkeypatch, caplog):
    clock, stall = Clock(monkeypatch), Stall()
    def extract(identifier, options):
        if 'proxy' in options:
            raise youtube_says(NETWORK, expected=False)
        stall()
    extraction = Mock(side_effect=extract)
    client = host(tmp_path, unreachable, extraction, downloader=download, song_proxy=PROXY, limits=STALL_LIMITS)
    try:
        assert ask(client).status_code == 502
        clock.shift = 121  # IPv6 may be tried again.
        assert ask(client, '/prepare', SECOND).status_code == 502
        assert tries(extraction) == ['fast IPv6', 'deno IPv6', 'fast', 'deno']
    finally:
        stall.end()
    extraction.side_effect = any_song
    assert ask(client, '/prepare', 'cBcDeFgH123').status_code == 200
    assert tries(extraction)[4:] == ['fast IPv6']
    assert failure_lines(caplog) == [
        'Song failed: fast IPv6 error, deno IPv6 error, fast timeout, deno timeout, relay unreachable',
        # Waiting in line is no reason to skip IPv4: only the time was over.
        'Song failed: fast IPv6 busy, deno IPv6 busy, fast timeout, relay unreachable']


def test_without_the_setting_waiting_behind_a_dropped_try_still_pauses(tmp_path, monkeypatch, caplog):
    clock, stall = Clock(monkeypatch), Stall()
    extraction = Mock(side_effect=lambda *args: stall())
    client = host(tmp_path, unreachable, extraction, downloader=download, limits=STALL_LIMITS)
    try:
        assert ask(client).status_code == 502
        clock.shift = 121  # The first song's pause is over.
        assert ask(client, '/prepare', SECOND).status_code == 502
    finally:
        stall.end()
    extraction.side_effect = any_song
    clock.shift = 235
    assert ask(client, '/prepare', SECOND).status_code == 502 and extraction.call_count == 2
    clock.shift = 243
    assert ask(client, '/prepare', SECOND).status_code == 200 and tries(extraction) == ['fast', 'deno', 'fast']
    assert failure_lines(caplog) == ['Song failed: fast timeout, deno timeout, relay unreachable',
                                     'Song failed: fast busy, deno busy, relay unreachable',
                                     'Song failed: fast paused, relay unreachable']


@pytest.mark.parametrize('route,line', [
    ('/prepare', 'Song failed: fast IPv6 error, deno IPv6 error, fast blocked, relay unreachable'),
    ('/load', 'Search failed: lookup IPv6 error, lookup blocked, relay unreachable')])
def test_the_installed_yt_dlp_reports_a_proxy_that_is_down_as_a_fault_of_the_connection(
        tmp_path, monkeypatch, caplog, route, line):
    yt_dlp = pytest.importorskip('yt_dlp')
    import socket

    from yt_dlp.networking import Response
    from yt_dlp.networking.exceptions import HTTPError
    real = yt_dlp.YoutubeDL.urlopen
    with socket.socket() as unused:
        unused.bind(('127.0.0.1', 0))
        proxy = f'http://127.0.0.1:{unused.getsockname()[1]}'  # Nobody listens there: a connection is refused.

    def urlopen(self, request):  # Only the refused proxy is really asked; IPv4 is a stand-in that is blocked.
        if self.params.get('proxy') == proxy:
            return real(self, request)
        url = request if isinstance(request, str) else request.url
        raise HTTPError(Response(io.BytesIO(), url, {}, status=429))
    monkeypatch.setattr(yt_dlp.YoutubeDL, 'urlopen', urlopen)
    client = TestClient(create_app(TOKEN, cache_dir=tmp_path, relay_url='http://100.64.0.1:2334',
                                   relay_token='y' * 40, transport=httpx.MockTransport(unreachable), song_proxy=proxy))
    assert ask(client, route).status_code == 502
    assert failure_lines(caplog) == [line]
