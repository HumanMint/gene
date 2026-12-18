import asyncio
import copy
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import discord
import pytest
from discord.ext import commands as discord_commands
from redbot.cogs.audio.audio_dataclasses import Query
from redbot.core import commands
from redbot.core.bot import Red

from gene.runtime_controls import ControlRunner
from tests.test_gene_controls import ACCEPTED, REFUSED, control_body

EMPTY_LOCAL_FOLDER = tempfile.TemporaryDirectory()  # Red's local-tracks folder, holding no tracks.


class OfflineRed(discord_commands.Bot):
    """Use installed Red's additive hook dispatcher, not discord.py's single hook."""
    _before_invoke = Red._before_invoke
    _red_before_invoke_method = Red._red_before_invoke_method
    before_invoke = Red.before_invoke
    remove_before_invoke_hook = Red.remove_before_invoke_hook

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self._red_before_invoke_objs = set()
        self.wait_until_red_ready = AsyncMock()


async def runtime():
    """Real Red commands/checks/parser with an offline Discord transport and fictional members."""
    bot = OfflineRed(command_prefix='!', intents=discord.Intents.none(), help_command=None, owner_ids={10})
    bot._connection.user = discord.ClientUser(state=bot._connection,
        data={'id': '99', 'username': 'Gene', 'discriminator': '0', 'avatar': None})
    bot.dispatch = Mock()
    bot.verify_permissions_hooks = AsyncMock(return_value=None)
    bot.cog_disabled_in_guild = AsyncMock(return_value=False)
    member = SimpleNamespace(id=20, name='user', display_name='current nick', discriminator='0',
                             bot=False, voice=None, roles=[], is_timed_out=lambda: False)
    guild = SimpleNamespace(id=123, unavailable=False, owner_id=10, me=bot.user,
        fetch_member=AsyncMock(return_value=member), get_member=lambda _: member)
    channel = SimpleNamespace(id=1, guild=guild, category=None, type=discord.ChannelType.text,
        permissions_for=lambda _: discord.Permissions.all(), send=AsyncMock())
    bot.get_guild = lambda _: guild
    bot.get_channel = lambda _: channel
    calls = []

    class Audio(commands.Cog):
        @commands.command(name='play')
        @commands.guild_only()
        @commands.check(lambda ctx: ctx.author.voice is not None)
        @commands.cooldown(1, 60, commands.BucketType.user)
        async def play(self, ctx, *, query: str):
            self.received.append(query)
            query = Query.process_input(query, self.local_folder_current_path)  # Red's play does this first.
            query = query.to_string_user()
            calls.append((ctx.author, query, ctx.message.id))
            await ctx.send(embed=discord.Embed(title='Track Enqueued', description=query))

        @commands.command(name='volume')
        @commands.guild_only()
        @commands.check(lambda ctx: ctx.author.voice is not None)
        async def volume(self, ctx, vol: int):
            calls.append(('volume', vol))
            await ctx.send(f'Volume set to {vol}')

        @commands.command(name='skip')
        @commands.guild_only()
        @commands.check(lambda ctx: ctx.author.voice is not None)
        async def skip(self, ctx):
            calls.append('skip')
            await ctx.send('Skipped')

        @commands.command(name='pause')
        async def pause(self, ctx):
            calls.append('toggle')
            await ctx.send('Paused')

        @commands.command(name='queue')
        async def queue(self, ctx):
            raise AssertionError('Interactive reaction menu must not be opened')

    audio = Audio()
    audio.received = []
    audio.local_folder_current_path = Path(EMPTY_LOCAL_FOLDER.name)
    audio.requires.ready_event.set()
    for cmd in audio.get_commands():
        cmd.requires.ready_event.set()
    await bot.add_cog(audio)
    cog = SimpleNamespace(guild_id=123, api=AsyncMock())
    claim = {**control_body(), 'id': 'request', 'lease': 'a'*32}
    message = discord.Message(state=bot._connection, channel=channel, data={
        'id': claim['source']['id'], 'type': 0, 'content': claim['request_text'],
        'author': {'id': '20', 'username': 'user', 'discriminator': '0', 'avatar': None},
        'attachments': [], 'embeds': [], 'mentions': [], 'mention_roles': [], 'pinned': False,
        'mention_everyone': False, 'tts': False, 'edited_timestamp': None})
    # An old cached member must not supply the execution identity/roles.
    message.author = SimpleNamespace(id=20, bot=False, name='old nick')
    channel.fetch_message = AsyncMock(return_value=message)
    return bot, ControlRunner(bot), cog, claim, member, channel, calls, message


def test_red_hook_dispatch_does_not_reenter_and_unload_preserves_other_hooks():
    async def scenario():
        bot, runner, cog, claim, member, channel, calls, message = await runtime()
        # Fail immediately on recursion rather than allocating tasks until OOM.
        bot.wait_until_red_ready.side_effect = [None, AssertionError('Recursive Red hook dispatcher')]
        other = AsyncMock()
        bot.before_invoke(other)
        member.voice = SimpleNamespace(channel=SimpleNamespace(id=8))
        try:
            result = await runner.execute(cog, claim)
            assert 'Track Enqueued' in result['output']
            assert len(calls) == 1
            other.assert_awaited_once()
            await runner.close()
            assert runner.before not in bot._red_before_invoke_objs
            assert other in bot._red_before_invoke_objs
        finally:
            await bot.close()
    asyncio.run(scenario())


def test_real_red_permission_and_cooldown_pipeline_and_current_member():
    async def scenario():
        bot, runner, cog, claim, member, channel, calls, message = await runtime()
        try:
            assert 'blocked' in await runner.execute(cog, claim)
            assert not calls
            member.voice = SimpleNamespace(channel=SimpleNamespace(id=8))
            result = await runner.execute(cog, claim)
            assert 'Track Enqueued' in result['output']
            assert calls == [(member, 'Porter Robinson Sad Machine', message.id)]
            assert 'blocked' in await runner.execute(cog, claim)  # Red cooldown still applies.
            assert len(calls) == 1
            channel.send.assert_not_awaited()
            assert message.content == claim['request_text'] and message.author.name == 'old nick'
            channel.guild.fetch_member.assert_awaited_with(20)
        finally:
            await bot.close()
    asyncio.run(scenario())


def test_normal_prefix_command_uses_red_hooks_without_dm_routing():
    async def scenario():
        bot, runner, _, _, member, channel, calls, message = await runtime()
        member.voice = SimpleNamespace(channel=SimpleNamespace(id=8))
        message.author = member
        message.content = '!play Sad Machine'
        bot.wait_until_red_ready.side_effect = [None, AssertionError('Recursive Red hook dispatcher')]
        try:
            ctx = await bot.get_context(message, cls=commands.Context)
            ctx.send = AsyncMock()
            with patch('lavalink.get_player') as player:
                await bot.invoke(ctx)
                player.assert_not_called()
            assert not ctx.command_failed and len(calls) == 1
            ctx.send.assert_awaited_once()
        finally:
            await runner.close()
            await bot.close()
    asyncio.run(scenario())


@pytest.mark.parametrize('boundary', ['edited', 'webhook', 'different_author', 'channel_access', 'wrong_guild', 'no_member', 'wrong_source'])
def test_runtime_rechecks_discord_event_and_access_before_start(boundary):
    async def scenario():
        bot, runner, cog, claim, member, channel, calls, message = await runtime()
        member.voice = SimpleNamespace(channel=SimpleNamespace(id=8))
        if boundary == 'edited':
            message.content = 'never mind'
        elif boundary == 'webhook':
            message.webhook_id = 90
        elif boundary == 'different_author':
            message.author.id = 30
        elif boundary == 'channel_access':
            channel.permissions_for = lambda _: discord.Permissions.none()
        elif boundary == 'wrong_guild':
            claim['guild_id'] = '777'
        elif boundary == 'no_member':
            channel.guild.fetch_member.return_value = None
        else:
            claim['source']['channel_id'] = '2'
        try:
            assert 'blocked' in await runner.execute(cog, claim)
            assert not calls
            cog.api.assert_not_awaited()
        finally:
            await bot.close()
    asyncio.run(scenario())


def test_verified_dm_uses_same_red_permissions_without_posting_fake_messages():
    async def scenario():
        bot, runner, cog, claim, member, channel, calls, _ = await runtime()
        claim['source'].update(guild_id=None, channel_id='999')
        claim['conversation_id'] = 'private:999'
        member.voice = SimpleNamespace(channel=SimpleNamespace(id=8))
        try:
            result = await runner.execute(cog, claim)
            assert 'Track Enqueued' in result['output'] and calls[0][0] is member
            channel.fetch_message.assert_not_awaited()
            channel.send.assert_not_awaited()
            cog.api.assert_awaited_once_with('POST', '/runtime/controls/request/start', {'lease': 'a'*32})
        finally:
            await bot.close()
    asyncio.run(scenario())


def test_disabled_queue_never_opens_menu_and_pause_does_not_toggle_twice():
    async def scenario():
        bot, runner, cog, claim, member, channel, calls, message = await runtime()
        try:
            for action, text in [('queue', 'fri whats in the queue'), ('pause', 'fri pause')]:
                claim.update(action=action, argument='', request_text=text)
                message.content = text
                cmd = bot.get_command(action)
                cmd.disable_in(channel.guild)
                with patch('lavalink.get_player', return_value=SimpleNamespace(paused=True)):
                    if action == 'queue':
                        with pytest.raises(commands.DisabledCommand):
                            await runner.execute(cog, claim)
                    else:
                        assert 'blocked' in await runner.execute(cog, claim)
                cmd.enable_in(channel.guild)
            with patch('lavalink.get_player', return_value=SimpleNamespace(paused=True)):
                assert 'already paused' in (await runner.execute(cog, claim))['output']
            assert not calls
        finally:
            await bot.close()
    asyncio.run(scenario())



def test_queue_adapter_preserves_red_before_and_after_hooks():
    async def scenario():
        bot, runner, cog, claim, member, channel, calls, message = await runtime()
        claim.update(action='queue', argument='', request_text='fri whats queued')
        message.content = claim['request_text']
        cmd = bot.get_command('queue')
        before, after = AsyncMock(), AsyncMock()
        cmd.before_invoke(before)
        cmd.after_invoke(after)
        try:
            with patch.object(runner, 'queue', return_value='Nothing queued') as read:
                assert (await runner.execute(cog, claim))['output'] == 'Nothing queued'
                before.assert_awaited_once()
                after.assert_awaited_once()
                read.assert_called_once()
            before.side_effect = commands.CheckFailure('Channel restricted by Audio hook')
            with patch.object(runner, 'queue') as read:
                with pytest.raises(commands.CheckFailure):
                    await runner.execute(cog, claim)
                read.assert_not_called()
        finally:
            await bot.close()
    asyncio.run(scenario())


def test_slow_red_operation_keeps_its_lifecycle_and_no_second_claim_starts():
    async def scenario():
        bot, runner, cog, claim, _, _, _, _ = await runtime()
        pending, started = asyncio.Event(), asyncio.Event()
        bot.wait_until_ready = AsyncMock()
        bot.is_closed = lambda: False
        bot.get_cog = lambda _: cog
        cog.api.return_value = claim
        async def operation(*args):
            started.set()
            await pending.wait()
            bot.is_closed = lambda: True
            return {'output': 'Track enqueued'}
        runner.execute = operation
        runner.start()
        try:
            await started.wait()
            assert not runner.task.done() and cog.api.await_count == 1
            # Fri/controller can report an uncertain result independently; no cancellation or retry.
            pending.set()
            with patch('gene.runtime_controls.asyncio.sleep', new=AsyncMock()):
                await runner.task
            assert cog.api.await_count == 2
            assert cog.api.await_args.args[1].endswith('/finish')
            assert cog.api.await_args.args[2]['output'] == 'Track enqueued'
        finally:
            await runner.close()
            await bot.close()
    asyncio.run(scenario())


def test_dm_notification_routing_occurs_after_red_permission_checks():
    async def scenario():
        bot, runner, cog, claim, member, channel, calls, _ = await runtime()
        claim['source'].update(guild_id=None, channel_id='999')
        claim['conversation_id'] = 'private:999'
        player = SimpleNamespace(store=Mock())
        try:
            with patch('lavalink.get_player', return_value=player):
                await runner.execute(cog, claim)
                player.store.assert_not_called()  # Not in voice; denied by Red.
                member.voice = SimpleNamespace(channel=SimpleNamespace(id=8))
                await runner.execute(cog, claim)
                player.store.assert_called_once_with('notify_channel', channel.id)
        finally:
            await runner.close()
            await bot.close()
    asyncio.run(scenario())


def asks(claim, message, action, argument, text):
    claim.update(action=action, argument=argument, request_text=text)
    message.content = text


@pytest.mark.parametrize('action,argument,text,shown', [
    ('play', 'daft punk', 'throw on daft punk', 'Track Enqueued'),
    ('volume', '40', 'crank it to 40', 'Volume set to 40'),
    ('skip', '', 'next track', 'Skipped'),
    ('play', 'Porter Robinson Sad Machine', 'fri play Sad Machine', 'Track Enqueued'),
])
def test_natural_phrasing_clears_red_without_an_english_gate(action, argument, text, shown):
    async def scenario():
        bot, runner, cog, claim, member, channel, calls, message = await runtime()
        member.voice = SimpleNamespace(channel=SimpleNamespace(id=8))
        asks(claim, message, action, argument, text)
        try:
            assert shown in (await runner.execute(cog, claim))['output'] and len(calls) == 1
        finally:
            await runner.close()
            await bot.close()
    asyncio.run(scenario())


@pytest.mark.parametrize('action,argument,text,why', [
    ('eval', 'x', 'run this', 'not allowlisted'), ('audioset', '', 'tweak audio', 'not allowlisted'),
    ('volume', '101', 'crank it to 101', 'range'), ('volume', '-1', 'quiet', 'range'),
    ('volume', '40;eval', 'crank it', 'injection'),
    ('play', 'http://youtube.com/watch?v=x', 'throw this on', 'scheme'),
    ('play', 'https://evil.example/x', 'throw this on', 'host'),
    ('play', 'file:///etc/passwd', 'throw this on', 'file'),
    ('play', 'daft punk\n!eval x', 'throw on daft punk', 'newline'),
    ('play', '../secret', 'throw this on', 'path'),
    ('skip', 'now', 'next track', 'argument on a no-argument action'),
])
def test_argument_allowlist_fences_still_raise(action, argument, text, why):
    async def scenario():
        bot, runner, cog, claim, member, channel, calls, message = await runtime()
        member.voice = SimpleNamespace(channel=SimpleNamespace(id=8))
        asks(claim, message, action, argument, text)
        try:
            with pytest.raises(ValueError):
                await runner.execute(cog, claim)
            assert not calls
            cog.api.assert_not_awaited()
        finally:
            await runner.close()
            await bot.close()
    asyncio.run(scenario())


MISSING = object()
UNUSABLE = ['', '   \n ', '\x00', '\x00 \x00', '<@99>', None, 123, MISSING]


def direct_message(claim, member):
    claim['source'].update(guild_id=None, channel_id='999')
    claim['conversation_id'] = 'private:999'
    member.voice = SimpleNamespace(channel=SimpleNamespace(id=8))


def set_text(holder, text):
    if text is MISSING:
        holder.pop('request_text', None)
    else:
        holder['request_text'] = text


@pytest.mark.parametrize('dm', [False, True])
@pytest.mark.parametrize('text', UNUSABLE)
def test_unusable_request_text_is_blocked_on_public_and_dm_claims(dm, text):
    async def scenario():
        bot, runner, cog, claim, member, channel, calls, message = await runtime()
        member.voice = SimpleNamespace(channel=SimpleNamespace(id=8))
        if dm:
            direct_message(claim, member)
        claim['addressed_bot_id'] = '99'
        set_text(claim, text)
        message.content = ''
        try:
            result = await runner.execute(cog, claim)
            assert 'blocked' in result and not calls
            cog.api.assert_not_awaited()
        finally:
            await runner.close()
            await bot.close()
    asyncio.run(scenario())


def test_missing_text_request_and_unavailable_command_are_blocked():
    async def scenario():
        bot, runner, cog, claim, member, channel, calls, message = await runtime()
        member.voice = SimpleNamespace(channel=SimpleNamespace(id=8))
        try:
            assert 'blocked' in await runner.execute(cog, {k: v for k, v in claim.items() if k != 'request_text'})
            assert 'blocked' in await runner.execute(cog, {**claim, 'request_text': None})
            bot.get_command('play').enabled = False
            assert 'blocked' in await runner.execute(cog, claim)
            assert not calls
        finally:
            await runner.close()
            await bot.close()
    asyncio.run(scenario())


@pytest.mark.parametrize('guard', ['no_voice', 'cooldown'])
def test_red_voice_and_cooldown_checks_still_apply_to_natural_phrasing(guard):
    async def scenario():
        bot, runner, cog, claim, member, channel, calls, message = await runtime()
        asks(claim, message, 'play', 'daft punk', 'throw on daft punk')
        try:
            if guard == 'cooldown':
                member.voice = SimpleNamespace(channel=SimpleNamespace(id=8))
                assert 'output' in await runner.execute(cog, claim)
            assert 'blocked' in await runner.execute(cog, claim) and len(calls) == (guard == 'cooldown')
        finally:
            await runner.close()
            await bot.close()
    asyncio.run(scenario())


def clarification(claim, **changes):
    origin = {'goal': 'play', 'revision': 0, 'request_text': 'throw something on',
              'source': {**claim['source'], 'id': str(int(claim['source']['id'])-(1000 << 22))}}
    return {**origin, **changes}


@pytest.mark.parametrize('tamper', ['none', 'origin_edited', 'origin_author', 'origin_webhook',
    'malformed', 'wrong_user', 'expired', 'ungrounded_argument', 'cancelled', 'wrong_goal', 'wrong_revision'])
def test_natural_clarification_continuation_is_grounded_and_refetched(tamper):
    async def scenario():
        bot, runner, cog, claim, member, channel, calls, message = await runtime()
        member.voice = SimpleNamespace(channel=SimpleNamespace(id=8))
        asks(claim, message, 'play', 'daft punk', 'daft punk')
        pending = clarification(claim)
        origin = copy.copy(message)
        origin.id, origin.content = int(pending['source']['id']), 'throw something on'
        origin.author = SimpleNamespace(id=20)
        if tamper == 'origin_edited':
            origin.content = 'never mind'
        elif tamper == 'origin_author':
            origin.author = SimpleNamespace(id=30)
        elif tamper == 'origin_webhook':
            origin.webhook_id = 90
        elif tamper == 'wrong_user':
            pending['source']['user_id'] = '21'
        elif tamper == 'expired':
            pending['source']['id'] = str(int(pending['source']['id'])-(400000 << 22))
        elif tamper == 'ungrounded_argument':
            claim['argument'] = 'someone else song'
        elif tamper == 'cancelled':
            message.content = claim['request_text'] = claim['argument'] = 'never mind'
        elif tamper == 'wrong_goal':
            pending['goal'] = 'volume'
        elif tamper == 'wrong_revision':
            pending['revision'] = 3
        claim['continuation'] = 'forged' if tamper == 'malformed' else pending
        channel.fetch_message = AsyncMock(side_effect=lambda mid: origin if mid == origin.id else message)
        try:
            result = await runner.execute(cog, claim)
            if tamper == 'none':
                assert 'Track Enqueued' in result['output'] and calls[0][1] == 'daft punk'
            else:
                assert 'blocked' in result and not calls
                cog.api.assert_not_awaited()
        finally:
            await runner.close()
            await bot.close()
    asyncio.run(scenario())


@pytest.mark.parametrize('dm', [False, True])
@pytest.mark.parametrize('text', UNUSABLE)
def test_unusable_origin_text_blocks_natural_continuations_on_public_and_dm(dm, text):
    async def scenario():
        bot, runner, cog, claim, member, channel, calls, message = await runtime()
        member.voice = SimpleNamespace(channel=SimpleNamespace(id=8))
        if dm:
            direct_message(claim, member)
        asks(claim, message, 'play', 'daft punk', 'daft punk')
        claim['addressed_bot_id'] = '99'
        pending = clarification(claim)
        set_text(pending, text)
        claim['continuation'] = pending
        origin = copy.copy(message)
        origin.id, origin.content, origin.author = int(pending['source']['id']), '', SimpleNamespace(id=20)
        channel.fetch_message = AsyncMock(side_effect=lambda mid: origin if mid == origin.id else message)
        try:
            result = await runner.execute(cog, claim)
            assert 'blocked' in result and not calls
            cog.api.assert_not_awaited()
        finally:
            await runner.close()
            await bot.close()
    asyncio.run(scenario())


def test_natural_dm_continuation_runs_without_refetching_messages():
    async def scenario():
        bot, runner, cog, claim, member, channel, calls, message = await runtime()
        direct_message(claim, member)
        asks(claim, message, 'play', 'daft punk', 'daft punk')
        claim['continuation'] = clarification(claim)
        try:
            assert 'Track Enqueued' in (await runner.execute(cog, claim))['output']
            assert calls[0][1] == 'daft punk'
        finally:
            await runner.close()
            await bot.close()
    asyncio.run(scenario())


def test_legacy_correction_and_grounded_payloads_still_run():
    async def scenario():
        for extra in ({'grounded': True}, {'correction_of': 'earlier'}, {'grounded': False, 'continuation': None}):
            bot, runner, cog, claim, member, channel, calls, message = await runtime()
            member.voice = SimpleNamespace(channel=SimpleNamespace(id=8))
            try:
                result = await runner.execute(cog, {**claim, **extra})
                assert 'Track Enqueued' in result['output'] and calls[0][1] == 'Porter Robinson Sad Machine'
            finally:
                await runner.close()
                await bot.close()
    asyncio.run(scenario())


def run_play(value, setup=None):
    async def scenario():
        bot, runner, cog, claim, member, channel, calls, message = await runtime()
        member.voice = SimpleNamespace(channel=SimpleNamespace(id=8))
        asks(claim, message, 'play', value, 'fri play '+value)
        if setup:
            setup(bot.get_cog('Audio'))
        try:
            try:
                result = await runner.execute(cog, claim)
            except Exception as exc:
                result = exc
            return result, calls, cog.api
        finally:
            await runner.close()
            await bot.close()
    return asyncio.run(scenario())


@pytest.mark.parametrize('value', ACCEPTED)
def test_song_titles_reach_red_play_unchanged(value):
    checked, audio_received = [], []
    parse = Query.process_input

    def spy(*args, **kwargs):
        checked.append(parse(*args, **kwargs))
        return checked[-1]

    with patch.object(Query, 'process_input', side_effect=spy):
        result, calls, api = run_play(value, lambda audio: setattr(audio, 'received', audio_received))
    assert 'Track Enqueued' in result['output']
    assert audio_received[0] is checked[0]
    # Red reads a leading 'list ' as its search-list prefix ('list of demands' plays 'of demands'); out of scope.
    expected = Query.process_input(value, Path(EMPTY_LOCAL_FOLDER.name)).to_string_user()
    assert [query for _, query, _ in calls] == [expected]
    api.assert_awaited_once()


@pytest.mark.parametrize('value', REFUSED)
def test_local_paths_and_source_prefixes_never_reach_red(value):
    result, calls, api = run_play(value)
    assert isinstance(result, ValueError)
    assert not calls
    api.assert_not_awaited()


@pytest.mark.parametrize('value', ['Back in Black', 'AC/DC Back in Black'])
def test_titles_matching_an_existing_local_track_are_blocked(value, tmp_path):
    (tmp_path/'localtracks'/'AC').mkdir(parents=True)
    (tmp_path/'localtracks'/'Back in Black').write_text('')
    (tmp_path/'localtracks'/'AC'/'DC Back in Black').write_text('')
    result, calls, api = run_play(value, lambda audio: setattr(audio, 'local_folder_current_path', tmp_path))
    assert result == {'blocked': 'Local files and source prefixes cannot be selected through Fri'}
    assert not calls
    api.assert_not_awaited()
    empty = tmp_path/'empty'
    empty.mkdir()
    result, calls, api = run_play(value, lambda audio: setattr(audio, 'local_folder_current_path', empty))
    assert 'Track Enqueued' in result['output'] and [query for _, query, _ in calls] == [value]


def test_unusable_local_track_check_fails_closed():
    with patch('redbot.cogs.audio.audio_dataclasses.Query.process_input', side_effect=RuntimeError('parser')):
        result, calls, api = run_play('daft punk')
    assert isinstance(result, RuntimeError) and not calls
    api.assert_not_awaited()
    result, calls, api = run_play('daft punk', lambda audio: setattr(audio, 'local_folder_current_path', None))
    assert isinstance(result, Exception) and not calls  # No folder and no Red config to read one from.
    api.assert_not_awaited()


def test_title_checked_before_start_is_what_red_plays_when_a_local_file_appears(tmp_path):
    (tmp_path/'localtracks'/'AC').mkdir(parents=True)
    value = 'AC/DC Back in Black.mp3'
    checked = []
    parse = Query.process_input

    def spy(*args, **kwargs):
        checked.append(parse(*args, **kwargs))
        return checked[-1]

    async def scenario():
        bot, runner, cog, claim, member, channel, calls, message = await runtime()
        member.voice = SimpleNamespace(channel=SimpleNamespace(id=8))
        asks(claim, message, 'play', value, 'fri play '+value)
        audio = bot.get_cog('Audio')
        audio.local_folder_current_path = tmp_path
        cog.api.side_effect = lambda *_: (tmp_path/'localtracks'/'AC'/'DC Back in Black.mp3').write_text('')
        try:
            with patch.object(Query, 'process_input', side_effect=spy):
                return await runner.execute(cog, claim), calls, audio.received
        finally:
            await runner.close()
            await bot.close()
    result, calls, received = asyncio.run(scenario())
    assert 'Track Enqueued' in result['output'] and len(calls) == 1
    assert received[0] is checked[0]
    assert checked[0].is_search and checked[0].is_youtube and not checked[0].is_local
    assert Query.process_input(value, tmp_path).is_local  # A fresh parse now would pick the local file.


def test_runtime_blocks_non_youtube_sources_even_without_the_argument_check():
    with patch('gene.runtime_controls.arguments'):
        for value in ('https:/\t/soundcloud.com/artist/song', 'spotify:track:x', 'sc Back in Black'):
            result, calls, api = run_play(value)
            assert result == {'blocked': 'Local files and source prefixes cannot be selected through Fri'}, value
            assert not calls
            api.assert_not_awaited()
        result, calls, api = run_play('https://www.youtube.com/watch?v=dQw4w9WgXcQ')
    assert 'Track Enqueued' in result['output'] and len(calls) == 1


@pytest.mark.parametrize('value', ACCEPTED)
def test_red_reads_every_accepted_value_as_a_youtube_search_or_url(value):
    query = Query.process_input(value, Path(EMPTY_LOCAL_FOLDER.name))
    assert not query.is_local
    if value.startswith('https://www.youtube.com/watch?'):
        assert query.is_url and query.is_youtube
    else:
        assert query.is_search and query.is_youtube
