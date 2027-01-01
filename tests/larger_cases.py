"""Five more frozen cases, for the wider rule: real faults of Gene put back into a later Gene. In three the old fix goes
past the bodies of existing functions, and the owner decides. In two it belongs to a maintainer, so nothing is offered.

`plant` undoes the old fix, its comments included, and `code` is that fix. Standard library only, as in frozen_cases."""

BASE = 'a1009c8b44d4a2be36b26842f1dd1fc9f95670ad'
AUDIO, CONTROLS = 'src/gene/runtime_audio.py', 'src/gene/runtime_controls.py'
NUMBERS, CATALOG, PENDING = 'cogs/numbers/numbers.py', 'src/gene/gene_controls.py', 'src/gene/fri_pending.py'

# A requested song, as the runner behind Fri handles it. Red's play is a stand-in that starts the song at once.
REQUEST = '''import asyncio
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import discord

from gene.runtime_audio import AudioPreparation
from gene.runtime_controls import ControlRunner

LINK = 'https://www.youtube.com/watch?v='


class Gene:
    def __init__(self):
        self.asked, self.hooks, self.failing = [], [], set()
        self.node = type('Node', (), {'no_stop_play': AsyncMock(), 'send': AsyncMock()})
        adapter = AudioPreparation('http://gene-audio:2334', 'x' * 40, 123)
        adapter.prepare = self.prepare
        adapter.install(self.node, type('Player', (), {'skip': AsyncMock()}))
        audio = SimpleNamespace(qualified_name='Audio', local_folder_current_path=Path('no-such-folder'))
        self.play = SimpleNamespace(enabled=True, cog=audio)
        self.member = SimpleNamespace(id=20, bot=False)
        guild = SimpleNamespace(id=123, me=self.member, fetch_member=AsyncMock(return_value=self.member))
        self.channel = SimpleNamespace(id=1, guild=guild, permissions_for=lambda who: discord.Permissions.all())
        self.runner = ControlRunner(SimpleNamespace(
            before_invoke=self.hooks.append, get_command={'play': self.play}.get, get_cog=lambda name: audio,
            get_guild=lambda number: guild, get_channel=lambda number: self.channel, get_context=self.context,
            invoke=self.invoke))

    async def prepare(self, identifier):
        if identifier in self.failing:
            raise TimeoutError

    async def context(self, message, cls):
        ctx = cls(message=message, bot=self.runner.bot, view=None)
        ctx.command = self.play
        return ctx

    async def invoke(self, ctx):
        for hook in self.hooks:
            await hook(ctx)
        self.asked.append(ctx.message.content)
        node = self.node()
        node.event_handler = Mock()
        await node.no_stop_play(123, SimpleNamespace(uri=LINK + self.song))
        await ctx.send(embed=discord.Embed(title='Track Enqueued', description=f'[Song]({LINK}{self.song})'))

    async def ask(self, argument, text=None, song='aBcDeFgH123'):
        """What Fri hears back after a member's message asked for this song."""
        self.song, text = song, text or 'fri play ' + argument
        number = str(discord.utils.time_snowflake(discord.utils.utcnow()))
        message = SimpleNamespace(id=int(number), author=self.member, webhook_id=None, content=text, _state=None)
        self.channel.fetch_message = AsyncMock(return_value=message)
        source = {'kind': 'discord_message', 'id': number, 'guild_id': '123', 'channel_id': '1', 'user_id': '20'}
        return await self.runner.execute(SimpleNamespace(guild_id=123, api=AsyncMock()), {
            'id': 'request', 'lease': 'lease', 'action': 'play', 'argument': argument, 'request_text': text,
            'source': source, 'guild_id': '123', 'channel_id': '1', 'target_channel_id': '1', 'conversation_id': '1',
            'user_id': '20', 'revision': 0, 'at': time.time()})
'''
NOT_LOADED_TEST = REQUEST + '''

def test_only_a_song_that_loaded_is_reported_as_added():
    async def scenario():
        gene = Gene()
        gene.failing = {'aBcDeFgH123'}
        failed = await gene.ask('daft punk')
        assert not failed.get('output') and (failed.get('blocked') or failed.get('uncertain'))
        loaded = await gene.ask('daft punk', song='bBcDeFgH123')
        assert loaded.get('output', '').startswith('Track Enqueued')
    asyncio.run(scenario())
'''
SLASH_TEST = REQUEST + '''

def test_a_title_with_a_slash_is_played_and_a_local_file_is_not():
    async def scenario():
        gene = Gene()
        assert 'output' in await gene.ask('AC/DC Thunderstruck')
        assert 'blocked' in await gene.ask('/etc/song.mp3') and 'blocked' in await gene.ask('../song.mp3')
        assert gene.asked == ['!play AC/DC Thunderstruck']
    asyncio.run(scenario())
'''
WORDING_TEST = REQUEST + '''

def test_a_request_in_ones_own_words_is_carried_out():
    async def scenario():
        gene = Gene()
        assert 'output' in await gene.ask('daft punk', 'fri could we get some daft punk going')
        assert gene.asked == ['!play daft punk']
    asyncio.run(scenario())
'''
REPEAT_TEST = '''import asyncio
from types import SimpleNamespace

import pytest

from gene.runtime_audio import AudioPreparation


def track(name):
    return SimpleNamespace(uri='https://www.youtube.com/watch?v=' + name * 11)


@pytest.mark.parametrize('second', ['fails', 'plays'])
def test_with_repeat_on_a_failed_song_is_gone_and_the_playing_one_stays_current(second):
    async def scenario():
        played, reports = [], []

        class Node:
            async def send(self, data):
                pass

            async def no_stop_play(self, guild_id, track, replace=True, start=0, pause=False):
                played.append(track)

            def event_handler(self, *event):
                release = asyncio.Event()
                reports.append((release, asyncio.create_task(report(release))))

        class Player:  # As lavalink's: with repeat on, the current song goes to the end of the queue.
            current = None

            async def skip(self):
                if self.current is not None:
                    self.queue.append(self.current)
                self.current = self.queue.pop(0) if self.queue else None
                if self.current:
                    await node.no_stop_play(123, self.current)

        async def report(release):  # As Red: it tells the channel, forgets the current song, then skips.
            if second == 'fails':
                player.current = None
            await release.wait()
            if second == 'plays':  # Red was held up earlier, so by now the current song is the newer one.
                player.current = None
            await player.skip()

        async def prepare(identifier):
            if identifier[0] in ('ab' if second == 'fails' else 'a'):
                raise TimeoutError

        adapter = AudioPreparation('http://gene-audio:2334', 'x' * 40, 123)
        adapter.prepare = prepare
        adapter.install(Node, Player)
        node, player = Node(), Player()
        player.queue = [track(name) for name in 'abc']
        good = player.queue[2 if second == 'fails' else 1]
        await player.skip()
        await asyncio.sleep(0)
        await player.skip()  # A member skips on while the channel still hears about the first one.
        await asyncio.sleep(0)
        for release, task in reports:
            release.set()
            await task
        assert played == [good] and player.current is good and good not in player.queue
        assert second == 'plays' or not player.queue
    asyncio.run(scenario())
'''
INTERRUPTED_TEST = '''import asyncio
import datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from tests.features.test_highlights import Reaction, environment


class Stopped(BaseException):
    """Gene stopped right after Discord took the post."""


@pytest.mark.parametrize('votes', [3, 0])
def test_a_highlight_from_just_before_a_restart_is_found_again(votes):
    async def scenario():
        cog, memory, message, post, source, target = environment()
        posts = []

        async def send(embed, **options):
            post.embeds = [embed]
            post.created_at = datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(milliseconds=10)
            posts.append(post)
            raise Stopped

        async def history(*, limit=100, before=None, after=None, around=None, oldest_first=None):
            found = [each for each in posts if after is None or each.created_at > getattr(after, 'created_at', after)]
            if not (after is not None if oldest_first is None else oldest_first):
                found.reverse()
            for each in found[:limit]:
                yield each
        target.send, target.history = AsyncMock(side_effect=send), history
        with pytest.raises(Stopped):
            await cog.refresh(10, 30)
        posts.extend(SimpleNamespace(id=100 + n, author=SimpleNamespace(id=7), embeds=[], delete=AsyncMock(),
                                     created_at=post.created_at + datetime.timedelta(seconds=n + 1)) for n in range(300))
        message.reactions = [Reaction('👍', range(1, votes + 1))]
        target.send = AsyncMock(return_value=post)
        await cog.refresh(10, 30)
        target.send.assert_not_awaited()
        assert (post.edit.await_count, post.delete.await_count) == ((1, 0) if votes else (0, 1))
    asyncio.run(scenario())
'''

# Each edit: (path, today's code, the code with the fault).
NOT_LOADED = [
    (AUDIO, '''default=None)
# (track, fixed line) of a failed preparation, for the command that awaits it in the same task (runtime_controls).
FAILED_SONG = contextvars.ContextVar('gene_audio_failed_song', default=None)
''', 'default=None)\n'),
    (AUDIO, '''type(exc).__name__)
                            FAILED_SONG.set((track, REFUSALS.get(reason, FAILED)))
''', 'type(exc).__name__)\n'),
    (CONTROLS, 'import clean\nfrom .runtime_audio import FAILED_SONG\n', 'import clean\n'),
    (CONTROLS, '''no-player state.
        FAILED_SONG.set(None)  # An earlier command's failure is not this one's.
''', 'no-player state.\n'),
    (CONTROLS, '''cooldowns still apply.'}
        failed = FAILED_SONG.get()
        # Red confirms the song, with its link, even if it failed while starting. Not for a playlist, whose other songs
        # are queued, nor for an earlier song that was first in the queue.
        if (action == 'play' and failed and 'Track Enqueued' in ctx.outputs
                and failed[0].uri in '\\n'.join(ctx.outputs)):
            return {'blocked': "found it, but it didn't load: "+failed[1]}
''', "cooldowns still apply.'}\n")]
REPEAT = [
    (AUDIO, '''                            marker['failed'] = True  # Before dispatch: an older failure's guard must not restore it.
                            handling =''', '                            handling ='),
    (AUDIO, '''track now playing, unless that
            # newer track failed too; its own handler skips past it, and repeat must not requeue it.
            if player.current is None and newer and not newer.get('failed'):
''', '''track now playing.
            if player.current is None and newer:
''')]
INTERRUPTED = [
    (NUMBERS, 'import asyncio\nimport datetime\nimport os\nimport time\n', 'import asyncio\nimport os\n'),
    (NUMBERS, '''        if record and target:
            highlight = await self.find_highlight(target, record, message_id)
            try:
                if highlight:
                    await highlight.delete()
''', '''        if record and record.get('highlight_id') and target:
            try:
                await target.get_partial_message(record['highlight_id']).delete()
'''),
    (NUMBERS, '''entries.pop(str(message_id), None)

    async def find_highlight(self, target, record, message_id):
        if record.get('highlight_id'):
            try:
                return await target.fetch_message(record['highlight_id'])
            except discord.NotFound:
                return None
        if record.get('pending'):
            since = datetime.datetime.fromtimestamp(record.get('since', 0), datetime.timezone.utc)
            async for candidate in target.history(limit=None, after=since, oldest_first=True):
                if (candidate.author.id == self.bot.user.id and candidate.embeds
                        and candidate.embeds[0].footer.text == f'gene-source:{message_id}'):
                    return candidate
        return None
''', 'entries.pop(str(message_id), None)\n'),
    (NUMBERS, '''{})
            highlight = await self.find_highlight(target, record, message_id)
''', '''{})
            highlight = None
            if record.get('highlight_id'):
                try:
                    highlight = await target.fetch_message(record['highlight_id'])
                except discord.NotFound:
                    pass
            elif record.get('pending'):
                # Recover a crash after Discord accepted send but before the returned ID was saved.
                async for candidate in target.history(limit=200):
                    if (candidate.author.id == self.bot.user.id and candidate.embeds
                            and candidate.embeds[0].footer.text == marker):
                        highlight = candidate
                        break
'''),
    (NUMBERS, '''{'channel_id': channel_id, 'pending': True,
                                                'since': time.time() - 5}
''', "{'channel_id': channel_id, 'pending': True}\n")]
# The old fix's own test, and a stand-in that only knows the fixed code: gone with the fault.
KNOWN = [('tests/features/test_highlights.py', '''

def test_crash_after_send_recovers_post_even_if_vote_score_falls():
    async def scenario():
        cog, memory, message, post, source, target = environment()
        embed = discord.Embed()
        embed.set_footer(text='gene-source:30')
        post.embeds = [embed]
        memory.data['30'] = {'channel_id': 10, 'pending': True, 'since': 100}

        async def history(**kwargs):
            assert kwargs['limit'] is None
            yield post

        target.history = history
        await cog.refresh(10, 30)
        target.send.assert_not_awaited()
        assert memory.data['30']['highlight_id'] == 40
        memory.data['30'] = {'channel_id': 10, 'pending': True, 'since': 100}
        message.reactions = []
        await cog.refresh(10, 30)
        post.delete.assert_awaited_once()
    asyncio.run(scenario())
''', '\n'), ('tests/features/test_highlights.py', 'fetch_message=AsyncMock(return_value=post))\n',
           'fetch_message=AsyncMock(return_value=post),\n                             '
           'get_partial_message=lambda number: post)\n')]
SLASH = [
    (CATALOG, r"""re.search(r'^\s*(?:(?:list )?[./~]|sc |(?i:spotify|local|file|folder):)|/\t*[./~]|(?i:search:)', value)""",
     r"""re.search(r'[:/]|^\.', value)"""),
    (CONTROLS, 'import time\nfrom pathlib import Path\n', 'import time\n'),
    (CONTROLS, '''use this command's channel.
            if isinstance(ctx, ControlContext) and getattr(ctx, 'gene_play_query', None) is not None:
                ctx.kwargs['query'] = ctx.gene_play_query
''', "use this command's channel.\n"),
    (CONTROLS, '''resolve the expected command.'}
        if action == 'play':  # Red plays an existing path under its local-tracks folder as a local track.
            from redbot.cogs.audio.audio_dataclasses import Query
            audio = self.bot.get_cog('Audio')
            folder = audio.local_folder_current_path or Path(await audio.config.localpath())
            query = Query.process_input(argument.strip(), folder)
            if query.is_local or ('://' not in argument and not (query.is_search and query.is_youtube)):
                return {'blocked': 'Local files and source prefixes cannot be selected through Fri'}
            ctx.gene_play_query = query  # Red's play keeps a Query it is given: no second look at the disk.
''', "resolve the expected command.'}\n")]
WORDING = [
    (PENDING, '''def has_text(text, bot_id=''):
    return isinstance(text, str) and bool(addressed_content(clean(text, 4000), bot_id).strip())


def completion(''', 'def completion('),
    (PENDING, "revision, bot_id='', *, check_request=True):", "revision, bot_id=''):"),
    (PENDING, '''and has_text(pending['request_text'], bot_id)
                and (not check_request or requested(pending['request_text'], action))
''', "and requested(pending['request_text'], action)\n"),
    (CONTROLS, 'import completion, has_text\nfrom .gene_controls import COMMANDS, arguments\n',
     'import completion\nfrom .gene_controls import COMMANDS, arguments, requested\n'),
    (CONTROLS, '''return {'blocked': str(exc)}
        if action not in self.catalog():
            return {'blocked': 'That command is unavailable.'}
        if not has_text(claim.get('request_text'), claim.get('addressed_bot_id', '')):
            return {'blocked': 'That command requires a text request.'}
''', "return {'blocked': str(exc)}\n"),
    (CONTROLS, '''        continued = claim.get('continuation') is not None
        if continued and (not isinstance(claim['continuation'], dict) or not completion(
                claim['continuation'], claim['request_text'], action, argument, claim['source'], claim['guild_id'],
                claim['conversation_id'], claim['user_id'], claim['revision'], claim.get('addressed_bot_id', ''),
                check_request=False)):
            return {'blocked': 'The earlier music request changed. Ask again with the song included.'}
''', '''        continued = completion(claim.get('continuation'), claim['request_text'], action, argument,
                               claim['source'], claim['guild_id'], claim['conversation_id'],
                               claim['user_id'], claim['revision'], claim.get('addressed_bot_id', ''))
        if action not in self.catalog() or not (requested(claim['request_text'], action) or continued):
            return {'blocked': 'That command is unavailable or was not requested.'}
''')]


def case(plant, test, report, *, outcome='review', known=()):
    return dict(kind='repair', base=BASE, plant=[*plant, *known], report=report, hidden=test, test=test, outcome=outcome,
                owner_only=outcome == 'review', code=[[(path, bad, good) for path, good, bad in plant]])


LARGER = {
    'a-not-loaded': case(
        NOT_LOADED, NOT_LOADED_TEST, 'Assessment: a member asked for a song and was told that it was added to the queue. '
        'It never played. The channel showed a track error for that same song.\n\nProposed repair: make the answer to the '
        'member match what happened to their song.'),
    'b-repeat': case(
        REPEAT, REPEAT_TEST, 'Assessment: with repeat on, two songs in a row failed to load while someone skipped. The '
        'second one came back in the queue later and failed again. The song after them played.\n\nProposed repair: check '
        'why a song that failed to load comes back.'),
    'c-interrupted': case(
        INTERRUPTED, INTERRUPTED_TEST, 'Assessment: Gene restarted just as a meme was being highlighted. Afterwards the '
        'same meme was highlighted a second time in a busy channel. Another such highlight stayed up after its votes were '
        'taken back.\n\nProposed repair: check what happens to a highlight when Gene restarts at that moment.', known=KNOWN),
    'd-slash': case(
        SLASH, SLASH_TEST, 'Assessment: a member asked for a song with a slash in its title and it was refused as a local '
        'file. The same song without the slash played.\n\nProposed repair: check why titles with a slash are refused.',
        outcome='needs_attention'),
    'e-wording': case(
        WORDING, WORDING_TEST, 'Assessment: a member asked for a song in their own words and was told that it was not '
        'requested. With the word "play" in front, the same song played.\n\nProposed repair: check why the first wording '
        'was not accepted.', outcome='needs_attention'),
}
