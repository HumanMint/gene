"""The audio node on the copy: it tells whoever connects how many players there are, as Lavalink does. It plays nothing."""

from pathlib import Path

from aiohttp import web


async def stats(request):
    socket = web.WebSocketResponse()
    await socket.prepare(request)
    players, playing = Path('/test/players').read_text().split()
    await socket.send_json({'op': 'stats', 'players': int(players), 'playingPlayers': int(playing)})
    async for _ in socket:
        pass
    return socket


app = web.Application()
app.router.add_get('/', stats)
web.run_app(app, host='127.0.0.1', port=2333, print=None)
