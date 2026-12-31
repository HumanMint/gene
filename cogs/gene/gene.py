from __future__ import annotations

import asyncio
import json
import logging
import os
import time
from pathlib import Path

import aiohttp
import discord
import lavalink
from discord.ext import tasks
from packaging.version import Version
from redbot import __version__ as red_version
from redbot.core import commands
from redbot.core.utils.chat_formatting import humanize_timedelta

from .audio_diagnostics import log_track_stuck
from .panel import HomeView, card, reply, sessions

LOG = logging.getLogger('gene')


class Gene(commands.Cog):
    """Gene's functional tools. Calm, concise, and accountable."""

    def __init__(self, bot):
        self.bot = bot
        self.started = time.time()
        self.guild_id = int(os.getenv('GENE_GUILD_ID') or 0)
        self.url = os.getenv('GENE_CONTROLLER_URL', 'http://controller:8787').rstrip('/')
        self.token = os.getenv('GENE_RUNTIME_TOKEN', '')
        self.session = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=15))
        self.health_path = Path(os.getenv('GENE_HEALTH_FILE', '/data/gene-health.json'))
        self.panel = HomeView(self)
        self.bot.add_view(self.panel)
        self.health.start()

    async def cog_load(self):
        lavalink.register_event_listener(self.audio_event)
        # Runs before this cog's commands are added, so the name is free for Gene's own card.
        self.red_info = self.bot.remove_command('info')

    async def audio_event(self, player, event_type, extra):
        log_track_stuck(player, event_type, extra, guild_id=self.guild_id)

    async def cog_unload(self):
        if self.red_info:  # First, so no later cleanup error can lose Red's command.
            self.bot.add_command(self.red_info)
        lavalink.unregister_event_listener(self.audio_event)
        self.health.cancel()
        self.panel.stop()
        await sessions(self).close_all()
        await self.session.close()

    async def cog_check(self, ctx):
        return ctx.guild is not None and ctx.guild.id == self.guild_id

    async def red_delete_data_for_user(self, *, requester, user_id):
        await self.api('POST', '/privacy/erase',
                       {'guild_id': str(self.guild_id), 'user_id': str(user_id)})

    @tasks.loop(seconds=10)
    async def health(self):
        if self.bot.is_ready():
            guild = self.bot.get_guild(self.guild_id)
            state = {'at': time.time(), 'guild_connected': guild is not None and not guild.unavailable,
                     'guild_id': self.guild_id, 'presence': str(self.bot._connection._status),
                     'sha': os.getenv('GENE_RELEASE_SHA', 'development')}
            runner = getattr(self.bot, '_gene_controls', None)
            state['controls_running'] = bool(runner and runner.task and not runner.task.done())
            self.health_path.parent.mkdir(parents=True, exist_ok=True)
            temporary = self.health_path.with_suffix('.tmp')
            temporary.write_text(json.dumps(state))
            temporary.replace(self.health_path)
            try:
                await self.api('POST', '/runtime/health', {
                    'guild_id': str(self.guild_id), 'sha': state['sha'], 'started': self.started,
                    'guild_connected': state['guild_connected'], 'controls_running': state['controls_running']})
            except commands.UserFeedbackCheckFailure:
                LOG.warning('Runtime health delivery unavailable; local heartbeat remains current')

    @health.before_loop
    async def before_health(self):
        await self.bot.wait_until_red_ready()

    async def api(self, method, path, payload=None):
        try:
            async with self.session.request(method, self.url + path, json=payload,
                headers={'Authorization': f'Bearer {self.token}'}) as response:
                data = await response.json()
                if response.status >= 400:
                    detail = data.get('detail', 'Controller rejected this request')
                    raise commands.UserFeedbackCheckFailure(str(detail))
                return data
        except (aiohttp.ClientError, TimeoutError) as exc:
            raise commands.UserFeedbackCheckFailure(
                'The workshop controller is unavailable. Gene\'s other commands still work.') from exc

    @staticmethod
    async def say(ctx, text):
        await ctx.send(text, allowed_mentions=discord.AllowedMentions.none())

    @staticmethod
    async def newer_red():
        """The owner's line about Red's version, or nothing when it is up to date."""
        from redbot.core.utils._internal_utils import fetch_latest_red_version
        try:
            async with asyncio.timeout(5):  # Red's own check sets no limit; the card must not wait on it.
                latest = (await fetch_latest_red_version()).version
        except Exception:  # Red's function works on whatever the web answered; the card goes out regardless.
            return "Couldn't check for a newer Red.\n"
        return f'Red {latest} is out; this is {red_version}.\n' if latest > Version(red_version) else ''

    @commands.command(name='info')
    @commands.guild_only()
    async def info(self, ctx):
        """What Gene does and how to start."""
        p = (await self.bot.get_valid_prefixes(ctx.guild))[0]
        sha = os.getenv('GENE_RELEASE_SHA', '')[:7] or 'development'
        newer = await self.newer_red() if await self.bot.is_owner(ctx.author) else ''
        await ctx.send(embed=card('Gene',
            "Music and server tools. For anything you'd rather ask in words, there's Fri.\n\n"
            '**Start here**\n'
            '`/gene menu` opens the buttons\n'
            f'`{p}play` plays a song name or YouTube link\n'
            f'`{p}help` lists every command\n\n'
            f'Version `{sha}`, started <t:{int(self.started)}:R>\n{newer}'
            'Built on [Red](https://github.com/Cog-Creators/Red-DiscordBot)'), view=self.panel,
            allowed_mentions=discord.AllowedMentions.none())

    @commands.hybrid_group(name='gene', invoke_without_command=True)
    @commands.guild_only()
    async def gene(self, ctx):
        """Music, server tools, and status."""
        await self.open_panel(ctx)

    async def open_panel(self, ctx):
        if ctx.interaction:
            await reply(self, ctx.interaction, embed=card('Gene', 'Music and server tools. Choose an action below.'),
                        view=HomeView(self, ctx.author.id))
            return
        await ctx.send(embed=card('Gene', 'Music and server tools. Choose an action below. '
            'Your menus and settings are shown only to you.'), view=self.panel,
            allowed_mentions=discord.AllowedMentions.none())

    @gene.command(name='menu')
    async def menu(self, ctx):
        """Open Gene's buttons, menus, and forms."""
        await self.open_panel(ctx)

    @gene.command(name='status')
    async def status(self, ctx):
        """Show the current release and how long Gene has been running."""
        state = await self.api('GET', '/status')
        # Words, not a Discord timestamp: Fri reads this answer as plain text. At least a second, as zero has no words.
        running = humanize_timedelta(seconds=max(1, time.time() - self.started), maximum_units=2)
        await self.say(ctx, f"Gene release: `{state['active_sha']}`. Music and server tools are ready. "
                            f'Running for {running}.')

    @gene.command(name='version')
    async def version(self, ctx):
        """Show the running release and selected worker model."""
        state = await self.api('GET', '/status')
        await self.say(ctx, f"Release: `{state['active_sha'] or 'not initialized'}`\n"
                            f"Worker: `{state['model']}`")

    @gene.command(name='forgetme')
    async def forgetme(self, ctx, confirm: bool = False):
        """Erase your stored requests/context and cancel pending work. Pass true to confirm."""
        if not confirm:
            await self.say(ctx, 'Use `gene forgetme true` to erase your request text, links, saved chats and '
                               'context and cancel pending proposals. Code, Discord posts, and backups are separate records.')
            return
        # The command message dates the erasure on Discord's clock (HumanMint/fri#337).
        await self.api('POST', '/privacy/erase', {'guild_id': str(ctx.guild.id), 'user_id': str(ctx.author.id),
                                                  'source_id': str(ctx.message.id)})
        await self.say(ctx, 'Your stored requests, chats, links, and approved context have been erased.')
