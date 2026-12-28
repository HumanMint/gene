import asyncio
import os
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from redbot.cogs.audio.audio_dataclasses import Query
from redbot.cogs.audio.core.commands.localtracks import LocalTrackCommands
from redbot.cogs.audio.core.utilities.local_tracks import LocalTrackUtilities


@pytest.mark.parametrize('written', ['relative', 'absolute'])
def test_local_tracks_stay_inside_their_folder(tmp_path, written):
    music = tmp_path / 'localtracks'
    album, outside = music / 'album', tmp_path / 'outside'
    for folder in (album, outside):
        folder.mkdir(parents=True)
        (folder / 'song.mp3').write_bytes(b'')

    def path(item):
        return str(item) if written == 'absolute' else os.path.relpath(item, music)

    def played(item):
        query = Query.process_input(path(item), music)
        return query.is_local, query.local_track_path and query.local_track_path.path

    class Cog:
        """What the real `local folder` command uses, with Red's own folder check and queueing step."""
        local_folder_current_path = music
        command_search = object()
        send_embed_msg = AsyncMock()
        localtracks_folder_exists = LocalTrackUtilities.localtracks_folder_exists
        _local_play_all = LocalTrackUtilities._local_play_all

    def queued(item):
        ctx = SimpleNamespace(invoke=AsyncMock(), invoked_with='folder')
        asyncio.run(LocalTrackCommands.command_local_folder.callback(Cog(), ctx, folder=path(item)))
        return [(call.args[0], call.kwargs['query'].local_track_path.path) for call in ctx.invoke.await_args_list]

    assert played(album / 'song.mp3') == (True, album / 'song.mp3')
    assert played(album) == (True, album)
    assert queued(album) == [(Cog.command_search, album)]
    Cog.send_embed_msg.assert_not_awaited()

    assert played(outside / 'song.mp3') == (False, None)
    assert played(outside) == (False, None)
    assert queued(outside) == []
    Cog.send_embed_msg.assert_awaited_once()
    assert Cog.send_embed_msg.await_args.kwargs['title'] == 'Folder Not Found'
