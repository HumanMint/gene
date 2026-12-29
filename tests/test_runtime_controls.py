import asyncio
import contextlib
import copy
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import discord
import lavalink
import pytest
from discord.ext import commands as discord_commands
from redbot.cogs.audio.audio_dataclasses import Query
from redbot.cogs.audio.core import Audio as RedAudio
from redbot.core import commands, data_manager
from redbot.core.bot import Red

from gene.control_store import Controls
from gene.fri_conversation import burst_continuation
from gene.runtime_controls import ControlRunner
from tests.conftest import control_body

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

        @commands.command(name='now')
        async def now(self, ctx):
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


@contextlib.asynccontextmanager
async def red(voice=True):
    """runtime() with the member in a voice channel, closed again afterwards."""
    parts = await runtime()
    bot, runner, _, _, member, *_ = parts
    if voice:
        member.voice = SimpleNamespace(channel=SimpleNamespace(id=8))
    try:
        yield parts
    finally:
        await runner.close()
        await bot.close()


def test_red_hook_dispatch_does_not_reenter_and_unload_preserves_other_hooks():
    async def scenario():
        async with red() as (bot, runner, cog, claim, member, channel, calls, message):
            # Fail immediately on recursion rather than allocating tasks until OOM.
            bot.wait_until_red_ready.side_effect = [None, AssertionError('Recursive Red hook dispatcher')]
            other = AsyncMock()
            bot.before_invoke(other)
            result = await runner.execute(cog, claim)
            assert 'Track Enqueued' in result['output']
            assert len(calls) == 1
            other.assert_awaited_once()
            await runner.close()
            assert runner.before not in bot._red_before_invoke_objs
            assert other in bot._red_before_invoke_objs
    asyncio.run(scenario())


def test_real_red_permission_and_cooldown_pipeline_and_current_member():
    async def scenario():
        async with red(voice=False) as (bot, runner, cog, claim, member, channel, calls, message):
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
    asyncio.run(scenario())


def test_normal_prefix_command_uses_red_hooks_without_dm_routing():
    async def scenario():
        async with red() as (bot, runner, _, _, member, channel, calls, message):
            message.author = member
            message.content = '!play Sad Machine'
            bot.wait_until_red_ready.side_effect = [None, AssertionError('Recursive Red hook dispatcher')]
            ctx = await bot.get_context(message, cls=commands.Context)
            ctx.send = AsyncMock()
            with patch('lavalink.get_player') as player:
                await bot.invoke(ctx)
                player.assert_not_called()
            assert not ctx.command_failed and len(calls) == 1
            ctx.send.assert_awaited_once()
    asyncio.run(scenario())


@pytest.mark.parametrize('boundary', ['edited', 'webhook', 'different_author', 'channel_access', 'wrong_guild', 'no_member', 'wrong_source'])
def test_runtime_rechecks_discord_event_and_access_before_start(boundary):
    async def scenario():
        async with red() as (bot, runner, cog, claim, member, channel, calls, message):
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
            assert 'blocked' in await runner.execute(cog, claim)
            assert not calls
            cog.api.assert_not_awaited()
    asyncio.run(scenario())


def test_verified_dm_uses_same_red_permissions_without_posting_fake_messages():
    async def scenario():
        async with red() as (bot, runner, cog, claim, member, channel, calls, _):
            claim['source'].update(guild_id=None, channel_id='999')
            claim['conversation_id'] = 'private:999'
            result = await runner.execute(cog, claim)
            assert 'Track Enqueued' in result['output'] and calls[0][0] is member
            channel.fetch_message.assert_not_awaited()
            channel.send.assert_not_awaited()
            cog.api.assert_awaited_once_with('POST', '/runtime/controls/request/start', {'lease': 'a'*32})
    asyncio.run(scenario())


def test_disabled_queue_never_opens_menu_and_pause_does_not_toggle_twice():
    async def scenario():
        async with red(voice=False) as (bot, runner, cog, claim, member, channel, calls, message):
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
    asyncio.run(scenario())



def test_queue_adapter_preserves_red_before_and_after_hooks():
    async def scenario():
        async with red(voice=False) as (bot, runner, cog, claim, member, channel, calls, message):
            claim.update(action='queue', argument='', request_text='fri whats queued')
            message.content = claim['request_text']
            cmd = bot.get_command('queue')
            before, after = AsyncMock(), AsyncMock()
            cmd.before_invoke(before)
            cmd.after_invoke(after)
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
    asyncio.run(scenario())


def test_slow_red_operation_keeps_its_lifecycle_and_no_second_claim_starts():
    async def scenario():
        async with red(voice=False) as (bot, runner, cog, claim, _, _, _, _):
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
            await started.wait()
            assert not runner.task.done() and cog.api.await_count == 1
            # Fri/controller can report an uncertain result independently; no cancellation or retry.
            pending.set()
            with patch('gene.runtime_controls.asyncio.sleep', new=AsyncMock()):
                await runner.task
            assert cog.api.await_count == 2
            assert cog.api.await_args.args[1].endswith('/finish')
            assert cog.api.await_args.args[2]['output'] == 'Track enqueued'
    asyncio.run(scenario())


class Polls:
    """Runs the real loop on a made-up clock: each poll answers after its seconds; pauses are recorded, not slept."""

    def __init__(self, *answers, results=(), cog=True):
        self.answers, self.results = list(answers), list(results)
        self.pauses, self.now, self.closed, self.busy, self.sent = [], 0.0, False, False, []
        bot = SimpleNamespace(before_invoke=Mock(), wait_until_ready=AsyncMock(), is_closed=lambda: self.closed,
                              get_command=lambda _: None, get_cog=lambda _: SimpleNamespace(api=self.api) if cog else None)
        self.runner = ControlRunner(bot)
        self.runner.execute = self.execute

    def next(self, answers):
        answer = answers.pop(0)
        if isinstance(answer, BaseException):
            raise answer
        return answer

    async def api(self, method, path, body):
        self.sent.append(path.rsplit('/', 1)[1])
        if self.sent[-1] == 'finish':
            assert not self.busy
            return self.next(self.results)
        seconds, claim = self.next(self.answers)
        self.now += seconds
        return claim

    async def execute(self, cog, claim):
        assert not self.busy
        self.busy = True
        await REAL_SLEEP(0)
        self.busy = False
        if isinstance(claim['result'], Exception):
            raise claim['result']
        return claim['result']

    async def sleep(self, seconds):
        self.pauses.append(seconds)
        self.closed = not self.answers

    def run(self):
        with (patch('gene.runtime_controls.asyncio.sleep', new=self.sleep),
              patch('gene.runtime_controls.time.monotonic', new=lambda: self.now)):
            asyncio.run(self.runner.run())
        return self.pauses


REAL_SLEEP = asyncio.sleep


def queued(result):
    return 0, {'id': 'request', 'lease': 'a'*32, 'result': result}


def test_two_commands_in_a_row_run_one_after_the_other_without_a_pause():
    polls = Polls(queued({'output': 'Track enqueued'}), queued({'blocked': 'Choose a volume'}), (0, None),
                  results=[{'ok': True}]*2)
    assert polls.run() == [0, 0, 2]
    assert polls.sent == ['poll', 'finish', 'poll', 'finish', 'poll']


@pytest.mark.parametrize('seconds,pause', [(0, 2), (0.9, 2), (1, 0), (8, 0)])
def test_only_a_poll_the_controller_held_open_is_repeated_at_once(seconds, pause):
    assert Polls((seconds, None), (seconds, None)).run() == [pause, pause]


@pytest.mark.parametrize('answers,results', [
    ([commands.UserFeedbackCheckFailure('unavailable')], []), ([RuntimeError('broken')], []),
    ([queued({'output': 'Done'})], [commands.UserFeedbackCheckFailure('unavailable')]),
    ([queued(RuntimeError('broken'))], [{'ok': True}]), ([queued(ValueError('broken'))], [{'ok': True}]),
    ([queued({'uncertain': 'Gene returned no confirmation'})], [{'ok': True}])],
    ids=['controller away', 'poll broke', 'finish failed', 'command broke', 'command refused', 'unconfirmed'])
def test_the_pause_stays_after_any_error(answers, results):
    polls = Polls(*answers, results=results)
    assert polls.run() == [2]
    assert polls.sent.count('poll') == 1


def test_the_pause_stays_without_the_gene_cog():
    polls = Polls((0, None), cog=False)
    async def sleep(seconds):
        polls.pauses.append(seconds)
        polls.closed = len(polls.pauses) == 3
    polls.sleep = sleep
    assert polls.run() == [2, 2, 2] and not polls.sent


@pytest.mark.parametrize('held', [True, False], ids=['during a held poll', 'between instant commands'])
def test_stopping_ends_the_loop_at_once(held):
    async def scenario():
        polls = Polls()
        polls.runner.bot.remove_before_invoke_hook = Mock()
        async def api(method, path, body):
            polls.sent.append(path)
            if held:
                await asyncio.Event().wait()
            return queued({'output': 'Done'})[1]
        polls.api = api
        polls.runner.bot.get_cog = lambda _: SimpleNamespace(api=api)
        polls.runner.start()
        while len(polls.sent) < (1 if held else 6):
            await REAL_SLEEP(0)
        await asyncio.wait_for(polls.runner.close(), 0.5)
        assert polls.runner.task.cancelled()
    asyncio.run(asyncio.wait_for(scenario(), 5))


def test_dm_notification_routing_occurs_after_red_permission_checks():
    async def scenario():
        async with red(voice=False) as (bot, runner, cog, claim, member, channel, calls, _):
            claim['source'].update(guild_id=None, channel_id='999')
            claim['conversation_id'] = 'private:999'
            player = SimpleNamespace(store=Mock())
            with patch('lavalink.get_player', return_value=player):
                await runner.execute(cog, claim)
                player.store.assert_not_called()  # Not in voice; denied by Red.
                member.voice = SimpleNamespace(channel=SimpleNamespace(id=8))
                await runner.execute(cog, claim)
                player.store.assert_called_once_with('notify_channel', channel.id)
    asyncio.run(scenario())


def asks(claim, message, action, argument, text):
    claim.update(action=action, argument=argument, request_text=text)
    message.content = text


@pytest.mark.parametrize('action,argument,text,shown', [
    ('play', 'daft punk', 'throw on daft punk', 'Track Enqueued'),
    ('volume', '40', 'crank it to 40', 'Volume set to 40'),
    ('skip', '', 'next track', 'Skipped'),
])
def test_natural_phrasing_clears_red_without_an_english_gate(action, argument, text, shown):
    async def scenario():
        async with red() as (bot, runner, cog, claim, member, channel, calls, message):
            asks(claim, message, action, argument, text)
            assert shown in (await runner.execute(cog, claim))['output'] and len(calls) == 1
    asyncio.run(scenario())


@pytest.mark.parametrize('action,argument,text', [('eval', 'x', 'run this'), ('play', '../secret', 'throw this on')])
def test_argument_allowlist_fences_still_refuse(action, argument, text):
    async def scenario():
        async with red() as (bot, runner, cog, claim, member, channel, calls, message):
            asks(claim, message, action, argument, text)
            assert list(await runner.execute(cog, claim)) == ['blocked']
            assert not calls
            cog.api.assert_not_awaited()
    asyncio.run(scenario())


def test_volume_zero_finishes_as_refused_and_never_reaches_red():
    async def scenario():
        async with red() as (bot, runner, cog, claim, member, channel, calls, message):
            asks(claim, message, 'volume', '0', 'fri volume 0')
            bot.wait_until_ready = AsyncMock()
            bot.is_closed = lambda: False
            bot.get_cog = lambda _: cog
            sent = []

            async def api(method, path, body):
                sent.append((path, body))
                if path.endswith('/finish'):
                    bot.is_closed = lambda: True
                return claim
            cog.api = api
            with patch('gene.runtime_controls.asyncio.sleep', new=AsyncMock()):
                await runner.run()
            assert [path for path, _ in sent] == ['/runtime/controls/poll', '/runtime/controls/request/finish']
            assert sent[1][1] == {'lease': 'a'*32, 'blocked': 'Choose a volume from 1 to 100'}
            assert not calls
    asyncio.run(scenario())


MISSING = object()
UNUSABLE = ['', '\x00 \x00', '<@99>', None, 123, MISSING]


def direct_message(claim, member):
    claim['source'].update(guild_id=None, channel_id='999')
    claim['conversation_id'] = 'private:999'
    member.voice = SimpleNamespace(channel=SimpleNamespace(id=8))


def set_text(holder, text):
    if text is MISSING:
        holder.pop('request_text', None)
    else:
        holder['request_text'] = text


@pytest.mark.parametrize('text', UNUSABLE)
def test_unusable_request_text_is_blocked(text):
    async def scenario():
        async with red() as (bot, runner, cog, claim, member, channel, calls, message):
            direct_message(claim, member)
            claim['addressed_bot_id'] = '99'
            set_text(claim, text)
            message.content = ''
            result = await runner.execute(cog, claim)
            assert 'blocked' in result and not calls
            cog.api.assert_not_awaited()
    asyncio.run(scenario())


def test_missing_text_request_and_unavailable_command_are_blocked():
    async def scenario():
        async with red() as (bot, runner, cog, claim, member, channel, calls, message):
            assert 'blocked' in await runner.execute(cog, {k: v for k, v in claim.items() if k != 'request_text'})
            assert 'blocked' in await runner.execute(cog, {**claim, 'request_text': None})
            bot.get_command('play').enabled = False
            assert 'blocked' in await runner.execute(cog, claim)
            assert not calls
    asyncio.run(scenario())


def clarification(claim, **changes):
    origin = {'goal': 'play', 'revision': 0, 'request_text': 'throw something on',
              'source': {**claim['source'], 'id': str(int(claim['source']['id'])-(1000 << 22))}}
    return {**origin, **changes}


@pytest.mark.parametrize('tamper', ['none', 'origin_edited', 'origin_author', 'origin_webhook',
    'origin_deleted', 'malformed', 'wrong_user', 'expired', 'ungrounded_argument', 'cancelled', 'wrong_goal', 'wrong_revision'])
def test_natural_clarification_continuation_is_grounded_and_refetched(tamper):
    async def scenario():
        async with red() as (bot, runner, cog, claim, member, channel, calls, message):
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
            async def fetch(mid):
                if mid == origin.id and tamper == 'origin_deleted':
                    raise discord.NotFound(SimpleNamespace(status=404, reason='Not Found'), 'gone')
                return origin if mid == origin.id else message
            channel.fetch_message = fetch
            if tamper == 'origin_deleted':
                with pytest.raises(discord.NotFound):
                    await runner.execute(cog, claim)
            else:
                result = await runner.execute(cog, claim)
                assert ('Track Enqueued' in result['output'] if tamper == 'none' else 'blocked' in result), result
            if tamper == 'none':
                assert calls[0][1] == 'daft punk'
            else:
                assert not calls
                cog.api.assert_not_awaited()
    asyncio.run(scenario())


@pytest.mark.parametrize('text', UNUSABLE)
def test_unusable_origin_text_blocks_natural_continuations(text):
    async def scenario():
        async with red() as (bot, runner, cog, claim, member, channel, calls, message):
            direct_message(claim, member)
            asks(claim, message, 'play', 'daft punk', 'daft punk')
            claim['addressed_bot_id'] = '99'
            pending = clarification(claim)
            set_text(pending, text)
            claim['continuation'] = pending
            origin = copy.copy(message)
            origin.id, origin.content, origin.author = int(pending['source']['id']), '', SimpleNamespace(id=20)
            channel.fetch_message = AsyncMock(side_effect=lambda mid: origin if mid == origin.id else message)
            result = await runner.execute(cog, claim)
            assert 'blocked' in result and not calls
            cog.api.assert_not_awaited()
    asyncio.run(scenario())


def pair(**changes):
    body = control_body(request_text='blind melon no rain', argument='blind melon no rain', **changes)
    original = {'source': {**body['source'], 'id': str(int(body['source']['id'])-(1000 << 22))}, 'text': 'fri play'}
    return {**body, 'burst_origin': original, 'continuation_id': original['source']['id']}


@pytest.mark.parametrize('change', ['actor', 'channel', 'guild', 'old', 'gap', 'same', 'cancel', 'argument', 'example', 'complete'])
def test_split_permission_rejects_scope_age_cancellation_and_invented_arguments(store, change):
    body = pair()
    original = body['burst_origin']
    if change in ('actor', 'channel', 'guild'):
        original['source'][{'actor': 'user_id', 'channel': 'channel_id', 'guild': 'guild_id'}[change]] = '777'
    elif change == 'old':
        body['source']['id'] = str(int(body['source']['id'])-(301000 << 22))
        original['source']['id'] = str(int(body['source']['id'])-(1000 << 22))
    elif change == 'gap':
        original['source']['id'] = str(int(body['source']['id'])-(6000 << 22))
    elif change == 'same':
        original['source']['id'] = body['source']['id']
    elif change == 'cancel':
        body['request_text'] = body['argument'] = 'never mind'
    elif change == 'argument':
        body['argument'] = 'someone else song'
    elif change == 'example':
        original['text'] = 'for example fri play'
    elif change == 'complete':
        original['text'] = 'fri play a different song'
    assert burst_continuation(original, body['source'], body['request_text'], 'play', body['argument'], 0) is None
    with pytest.raises(ValueError):
        Controls(store).enqueue(body)
    assert Controls(store).poll(['play']) is None


@pytest.mark.parametrize('changed', [False, True])
def test_a_split_request_plays_only_while_its_first_half_still_matches(store, changed):
    async def scenario():
        async with red() as (bot, runner, cog, claim, member, channel, calls, message):
            body = pair()
            controls = Controls(store)
            controls.enqueue(body)
            claim = controls.poll(['play'])
            message.id, message.content = int(body['source']['id']), body['request_text']
            origin = copy.copy(message)
            origin.id, origin.content = int(body['burst_origin']['source']['id']), 'fri play'
            channel.fetch_message = AsyncMock(side_effect=lambda mid: origin if mid == origin.id else message)
            if changed:
                claim['burst_origin']['text'] = 'fri play a different song'
            result = await runner.execute(cog, claim)
            if changed:
                assert result == {'blocked': 'That split request expired or changed. Send a complete request.'} and not calls
                cog.api.assert_not_awaited()
            else:
                assert 'Track Enqueued' in result['output'] and calls[0][1] == body['argument']
    asyncio.run(scenario())


def test_natural_dm_continuation_runs_without_refetching_messages():
    async def scenario():
        async with red() as (bot, runner, cog, claim, member, channel, calls, message):
            direct_message(claim, member)
            asks(claim, message, 'play', 'daft punk', 'daft punk')
            claim['continuation'] = clarification(claim)
            assert 'Track Enqueued' in (await runner.execute(cog, claim))['output']
            assert calls[0][1] == 'daft punk'
    asyncio.run(scenario())


def test_legacy_correction_and_grounded_payloads_still_run():
    async def scenario():
        for extra in ({'grounded': True}, {'correction_of': 'earlier'}, {'grounded': False, 'continuation': None}):
            async with red() as (bot, runner, cog, claim, member, channel, calls, message):
                result = await runner.execute(cog, {**claim, **extra})
                assert 'Track Enqueued' in result['output'] and calls[0][1] == 'Porter Robinson Sad Machine'
    asyncio.run(scenario())


def run_play(value, setup=None):
    async def scenario():
        async with red() as (bot, runner, cog, claim, member, channel, calls, message):
            asks(claim, message, 'play', value, 'fri play '+value)
            if setup:
                setup(bot.get_cog('Audio'))
            try:
                result = await runner.execute(cog, claim)
            except Exception as exc:
                result = exc
            return result, calls, cog.api
    return asyncio.run(scenario())


ACCEPTED = ['Re:Zero opening', 'Mission: Impossible theme', 'Re: Stacks', 'Song 2: Electric Boogaloo',
            'AC/DC Back in Black', 'Fate/stay night OST', 'youtube.com/watch', 'Mr. Brightside', 'daft punk',
            'list of demands', 'https://www.youtube.com/watch?v=dQw4w9WgXcQ', 'wait ...what',
            'hold on loosely .38 special', 'Artist / Title']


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


@pytest.mark.parametrize('value', ['Back in Black', 'AC/DC Back in Black'])
def test_titles_matching_an_existing_local_track_are_blocked(value, tmp_path):
    (tmp_path/'localtracks'/'AC').mkdir(parents=True)
    (tmp_path/'localtracks'/'Back in Black').write_text('')
    (tmp_path/'localtracks'/'AC'/'DC Back in Black').write_text('')
    result, calls, api = run_play(value, lambda audio: setattr(audio, 'local_folder_current_path', tmp_path))
    assert result == {'blocked': 'Local files and source prefixes cannot be selected through Fri'}
    assert not calls
    api.assert_not_awaited()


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
        async with red() as (bot, runner, cog, claim, member, channel, calls, message):
            asks(claim, message, 'play', value, 'fri play '+value)
            audio = bot.get_cog('Audio')
            audio.local_folder_current_path = tmp_path
            cog.api.side_effect = lambda *_: (tmp_path/'localtracks'/'AC'/'DC Back in Black.mp3').write_text('')
            with patch.object(Query, 'process_input', side_effect=spy):
                return await runner.execute(cog, claim), calls, audio.received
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


async def read_player(action, player, maximum=150):
    """One music read through execute(); player None means Lavalink has none for this server."""
    async with red(voice=False) as (bot, runner, cog, claim, member, channel, calls, message):
        asks(claim, message, action, '', 'fri what song is this')
        guild_from_id = Mock(return_value=SimpleNamespace(max_volume=AsyncMock(return_value=maximum)))
        bot.get_cog('Audio').config = SimpleNamespace(guild_from_id=guild_from_id)
        found = {'return_value': player} if player else {'side_effect': lavalink.PlayerNotFound}
        with patch('lavalink.get_player', **found):
            result = await runner.execute(cog, claim)
        assert [call.args for call in guild_from_id.call_args_list] == ([(123,)] if player else [])
        return result['output']


def music_player(*queued, volume=60, paused=False):
    current, *queue = [SimpleNamespace(title=title, author='Someone', length=226000, uri='https://youtu.be/HAIDqt2aUek',
                                       is_stream=False) for title in ('Sad Machine', *queued)]
    return SimpleNamespace(current=current, volume=volume, paused=paused, queue=queue)


def shows(output, *texts):
    """All of these, in this order. The words around them are free: the coding worker may change them, but not this file."""
    places = [output.find(text) for text in texts]
    return -1 not in places and places == sorted(places)


@pytest.mark.parametrize('action,queued', [('now_playing', []), ('queue', ['1. Shelter', '2. Goodbye'])])
@pytest.mark.parametrize('paused', [False, True])
@pytest.mark.parametrize('volume,maximum', [(60, 150), (60, 100), (60, 40)])
def test_music_reads_show_the_volume_and_the_server_maximum(action, queued, paused, volume, maximum):
    player = music_player('Shelter', 'Goodbye', volume=volume, paused=paused)
    output = asyncio.run(read_player(action, player, maximum))
    assert shows(output, 'Sad Machine', f'Volume: {volume} (server maximum: {maximum})', *queued), output
    assert ('Shelter' in output) is bool(queued)


@pytest.mark.parametrize('action,queued', [('now_playing', []), ('queue', ['1. Shelter'])])
def test_music_reads_without_a_current_track_still_show_the_volume(action, queued):
    player = music_player('Shelter')
    player.current = None
    output = asyncio.run(read_player(action, player))
    assert shows(output, 'Nothing is playing', 'Volume: 60 (server maximum: 150)', *queued), output


def test_the_server_maximum_is_the_one_red_stores(tmp_path, monkeypatch):
    monkeypatch.setattr(data_manager, 'basic_config',
                        {**data_manager.basic_config_default, 'DATA_PATH': str(tmp_path)})

    async def scenario():
        async with red(voice=False) as (bot, runner, cog, claim, member, channel, calls, message):
            asks(claim, message, 'now_playing', '', 'fri what song is this')
            audio = RedAudio(bot)
            await audio.session.close()
            bot.get_cog('Audio').config = audio.config
            shown = 'Volume: 60 (server maximum: {})'
            with patch('lavalink.get_player', return_value=music_player()):
                assert shown.format(150) in (await runner.execute(cog, claim))['output']
                await audio.config.guild(channel.guild).max_volume.set(40)
                assert shown.format(40) in (await runner.execute(cog, claim))['output']
    asyncio.run(scenario())


def test_an_empty_queue_still_says_so():
    output = asyncio.run(read_player('queue', music_player()))
    assert shows(output, 'Sad Machine', 'Volume: 60 (server maximum: 150)', 'queue is empty'), output


@pytest.mark.parametrize('action', ['now_playing', 'queue'])
def test_music_reads_without_a_player_say_so(action):
    assert shows(asyncio.run(read_player(action, None)), 'Nothing is playing', 'queue is empty')


def test_a_queue_cut_for_length_still_shows_the_volume():
    output = asyncio.run(read_player('queue', music_player(*['long title '*50]*10)))
    assert len(output) == 3000 and '10. long' not in output
    assert 'Volume: 60 (server maximum: 150)' in output
