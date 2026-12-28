import asyncio
import contextlib
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, Mock, patch

import aiohttp
import discord
import lavalink
import pytest
from discord.ext import commands as discord_commands
from packaging.version import Version
from redbot import __version__ as red_version
from redbot.core import commands
from redbot.core.bot import Red
from redbot.core.core_commands import Core as RedCore

from cogs.gene.gene import Gene

MEMBER, OWNER = 20, 10
STARTED = 1_700_000_000
NEWER = '99.0.0'
CARD = """Music and server tools. For anything you'd rather ask in words, there's Fri.

**Start here**
`/gene menu` opens the buttons
`!play` plays a song name or YouTube link
`!help` lists every command

Version `abcdef1`, started <t:1700000000:R>
Built on [Red](https://github.com/Cog-Creators/Red-DiscordBot)"""


class OfflineRed(Red):
    """Red's own command, cog and prefix handling, without its configuration or a connection."""

    def __init__(self, prefix):
        discord_commands.AutoShardedBot.__init__(self, command_prefix=[prefix], intents=discord.Intents.none(),
                                                 help_command=None, owner_ids={OWNER})
        self._red_before_invoke_objs, self._permissions_hooks, self.rpc_handlers = set(), [], {}
        self._connection.user = discord.ClientUser(state=self._connection,
            data={'id': '99', 'username': 'Gene', 'discriminator': '0', 'avatar': None})
        self.dispatch, self.wait_until_red_ready = Mock(), AsyncMock()
        self.verify_permissions_hooks = AsyncMock(return_value=None)
        self.cog_disabled_in_guild = AsyncMock(return_value=False)


class Core(commands.Cog):
    @commands.command(name='info')
    async def info(self, ctx):
        await ctx.send("Red's own info")


@contextlib.asynccontextmanager
async def loaded(prefix='!'):
    """A bot with Red's stand-in `info`, then Gene's cog; yields the bot and the earlier command."""
    with patch.dict('os.environ', GENE_GUILD_ID='123', GENE_RELEASE_SHA='abcdef1234567890'):
        bot = OfflineRed(prefix)
        await bot.add_cog(Core())
        earlier = bot.get_command('info')
        await bot.add_cog(Gene(bot))
        bot.get_cog('Gene').started = STARTED + 0.9
        try:
            yield bot, earlier
        finally:
            await bot.remove_cog('Gene')


async def ask(bot, user_id=MEMBER, prefix='!', guild_id=123):
    """The context of one `info` message after Red's real parsing and checks; no guild_id is a private message."""
    author = SimpleNamespace(id=user_id, name='user', bot=False, roles=[], voice=None)
    guild = SimpleNamespace(id=guild_id, me=bot.user, owner_id=1) if guild_id else None
    channel = SimpleNamespace(id=1, guild=guild, category=None,
                              type=discord.ChannelType.text if guild else discord.ChannelType.private,
                              permissions_for=lambda _: discord.Permissions.all())
    message = discord.Message(state=bot._connection, channel=channel, data={
        'id': '5', 'type': 0, 'content': prefix+'info', 'author': {
            'id': str(user_id), 'username': 'user', 'discriminator': '0', 'avatar': None},
        'attachments': [], 'embeds': [], 'mentions': [], 'mention_roles': [], 'pinned': False,
        'mention_everyone': False, 'tts': False, 'edited_timestamp': None})
    message.author = author
    ctx = await bot.get_context(message)
    ctx.send = AsyncMock()
    await bot.invoke(ctx)
    return ctx


async def info(bot, user_id=MEMBER, prefix='!'):
    """What `info` sends."""
    ctx = await ask(bot, user_id, prefix)
    ctx.send.assert_awaited_once()
    return ctx.send.call_args


def release(version):
    return SimpleNamespace(version=Version(version))


def red_release(**result):
    return patch('redbot.core.utils._internal_utils.fetch_latest_red_version', AsyncMock(**result))


def owner_card(**result):
    async def scenario():
        async with loaded() as (bot, _):
            with red_release(**result) as fetch:
                sent = await info(bot, OWNER)
            fetch.assert_awaited_once_with()
            return sent.kwargs['embed'].description
    return asyncio.run(scenario())


def test_a_member_gets_genes_card_with_the_panel_and_no_version_request():
    async def scenario():
        async with loaded() as (bot, _):
            cog = bot.get_cog('Gene')
            assert bot.get_command('info').cog is cog
            with red_release() as fetch:
                sent = await info(bot)
            fetch.assert_not_awaited()
            assert not sent.args and set(sent.kwargs) == {'embed', 'view', 'allowed_mentions'}
            assert sent.kwargs['view'] is cog.panel
            assert sent.kwargs['allowed_mentions'].to_dict() == {'parse': []}
            assert sent.kwargs['embed'].title == 'Gene' and sent.kwargs['embed'].description == CARD
    asyncio.run(scenario())


def test_removing_the_cog_restores_the_same_command_and_loading_again_works():
    async def scenario():
        async with loaded() as (bot, earlier):
            for _ in range(2):
                await bot.remove_cog('Gene')
                assert bot.get_command('info') is earlier
                assert (await info(bot)).args == ("Red's own info",)
                await bot.add_cog(Gene(bot))
                assert bot.get_command('info').cog is bot.get_cog('Gene')
    asyncio.run(scenario())


def test_the_installed_reds_own_info_is_replaced_and_given_back():
    async def scenario():
        async with loaded() as (bot, _):
            await bot.remove_cog('Gene')
            await bot.remove_cog('Core')
            bot.register_rpc_handler = Mock()
            await bot.add_cog(RedCore(bot))
            real = bot.get_command('info')
            assert real.callback is RedCore.info.callback
            await bot.add_cog(Gene(bot))
            assert (await info(bot)).kwargs['embed'].title == 'Gene'
            await bot.remove_cog('Gene')
            assert bot.get_command('info') is real
    asyncio.run(scenario())


def test_reds_command_is_back_even_when_a_later_unload_step_fails():
    async def scenario():
        async with loaded() as (bot, earlier):
            cog = bot.get_cog('Gene')
            with patch('cogs.gene.gene.lavalink.unregister_event_listener', side_effect=RuntimeError) as failing:
                await bot.remove_cog('Gene')
            failing.assert_called_once()
            assert bot.get_command('info') is earlier
            lavalink.unregister_event_listener(cog.audio_event)  # What the failed unload left running.
            cog.health.cancel()
            await cog.session.close()
    asyncio.run(scenario())


@pytest.mark.parametrize('guild_id', [None, 456])
def test_private_messages_and_other_servers_get_no_answer(guild_id):
    async def scenario():
        async with loaded() as (bot, _):
            ctx = await ask(bot, guild_id=guild_id)
            assert ctx.command is bot.get_command('info')
            ctx.send.assert_not_awaited()
            event, _, error = bot.dispatch.call_args.args
            # Red answers a NoPrivateMessage error, but stays silent for a plain failed check.
            assert event == 'command_error' and type(error) is commands.CheckFailure
    asyncio.run(scenario())


def test_nothing_is_restored_when_there_was_no_command_to_take():
    async def scenario():
        async with loaded() as (bot, _):
            await bot.remove_cog('Gene')
            bot.remove_command('info')
            await bot.add_cog(Gene(bot))
            await bot.remove_cog('Gene')
            assert bot.get_command('info') is None
    asyncio.run(scenario())


def test_the_card_shows_the_servers_own_prefix():
    async def scenario():
        async with loaded('g?') as (bot, _):
            return (await info(bot, prefix='g?')).kwargs['embed'].description
    assert asyncio.run(scenario()) == CARD.replace('`!', '`g?')


def test_a_build_without_a_release_says_development(monkeypatch):
    async def scenario():
        async with loaded() as (bot, _):
            for sha in ('', None):
                monkeypatch.setenv('GENE_RELEASE_SHA', '')
                if sha is None:
                    monkeypatch.delenv('GENE_RELEASE_SHA')
                assert 'Version `development`, started' in (await info(bot)).kwargs['embed'].description
    asyncio.run(scenario())


def test_the_owner_sees_a_newer_red_between_the_version_and_the_credit():
    credit = CARD.splitlines()[-1]
    assert owner_card(return_value=release(NEWER)) == CARD.replace(
        credit, f'Red 99.0.0 is out; this is {red_version}.\n{credit}')


@pytest.mark.parametrize('version', [red_version, '3.0.0'])
def test_the_owner_sees_no_extra_line_when_nothing_newer_is_out(version):
    assert owner_card(return_value=release(version)) == CARD


@pytest.mark.parametrize('error', [aiohttp.ClientError(), TimeoutError(), ValueError(), KeyError('info'),
                                   IndexError(), TypeError(), OSError()])
def test_the_owner_is_told_when_the_check_fails(error):
    credit = CARD.splitlines()[-1]
    assert owner_card(side_effect=error) == CARD.replace(credit, f"Couldn't check for a newer Red.\n{credit}")


def published(*versions):
    return {'files': [{'filename': f'red_discordbot-{version}-py3-none-any.whl'} for version in versions]}


@pytest.mark.parametrize('answer,line', [
    (published('3.5.0', NEWER), f'Red 99.0.0 is out; this is {red_version}.\n'), (published(red_version), ''),
    (published(), "Couldn't check for a newer Red.\n"), ({}, "Couldn't check for a newer Red.\n"),
    ([], "Couldn't check for a newer Red.\n"),
    *(({'files': files}, "Couldn't check for a newer Red.\n")
      for files in ([None], ['x'], 'abc', [{'filename': None}]))])
def test_reds_real_check_reads_the_published_list(answer, line):
    """Only the web answer is replaced, so a rename in Red fails here."""
    response = SimpleNamespace(json=AsyncMock(return_value=answer),
                               headers={'Content-Type': 'application/vnd.pypi.simple.v1+json'})
    web = MagicMock()
    web.get.return_value.__aenter__.return_value = response

    async def scenario():
        async with loaded() as (bot, _):
            with patch('aiohttp.ClientSession') as client:
                client.return_value.__aenter__.return_value = web
                sent = await info(bot, OWNER)
            web.get.assert_called_once()
            return sent.kwargs['embed'].description
    credit = CARD.splitlines()[-1]
    assert asyncio.run(scenario()) == CARD.replace(credit, line + credit)


def test_a_check_that_never_answers_still_sends_the_card(monkeypatch):
    async def never():
        await asyncio.Event().wait()

    limits, timeout = [], asyncio.timeout
    monkeypatch.setattr(asyncio, 'timeout', lambda seconds: limits.append(seconds) or timeout(0))
    assert "Couldn't check for a newer Red." in owner_card(side_effect=never)
    assert limits == [5]


def test_the_card_carries_none_of_reds_own_wording():
    for text in (CARD, owner_card(return_value=release(NEWER)), owner_card(side_effect=TimeoutError())):
        assert not any(word in text for word in ('Python', 'discord.py', 'Outdated', 'Bringing joy'))
