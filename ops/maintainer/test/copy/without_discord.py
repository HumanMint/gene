"""The starter of the copy's Gene: Red and Gene start as they always do, only Discord's two ends are made up here.

It goes into the test version of Gene that the copy installs (world.py), never into a released one. Everything after
the connection is real: the commands load, Gene writes its own health file and asks Fri's controller for work. A broken
function therefore breaks this Gene as it would break the real one."""

import asyncio
import os
from pathlib import Path

import discord

GUILD, OWNER, BOT, CHANNEL = (os.environ.get(name) or '0' for name in (
    'GENE_GUILD_ID', 'GENE_OWNER_ID', 'GENE_BOT_ID', 'GENE_MEME_SOURCE_CHANNEL_IDS'))
BOT = BOT if BOT != '0' else '400'
USER = {'id': BOT, 'username': 'test-gene', 'discriminator': '0', 'global_name': None, 'avatar': None, 'bot': True}
OWNER_USER = USER | {'id': OWNER, 'username': 'test-owner', 'bot': False}
APPLICATION = {'id': BOT, 'name': 'test-gene', 'description': '', 'icon': None, 'flags': 0, 'bot_public': False,
               'bot_require_code_grant': False, 'verify_key': '', 'owner': OWNER_USER, 'team': None}
SERVER = {'id': GUILD, 'name': 'test-server', 'owner_id': OWNER, 'unavailable': False, 'member_count': 2, 'channels': [],
          'roles': [{'id': GUILD, 'name': '@everyone', 'permissions': '0', 'position': 0, 'color': 0, 'hoist': False,
                     'managed': False, 'mentionable': False, 'flags': 0}],
          'members': [{'user': user, 'roles': [], 'joined_at': '2026-01-01T00:00:00+00:00', 'deaf': False, 'mute': False,
                       'flags': 0} for user in (USER, OWNER_USER)]}
REACTION = Path('/data/test-reaction')  # The copy touches it: somebody put a thumb under a post.


async def request(self, route, **kwargs):
    """What Discord answers at start. Anything else is no part of the copy."""
    if route.path == '/users/@me':
        return USER
    if route.path == '/oauth2/applications/@me':
        return APPLICATION
    if route.path == '/gateway/bot':
        return {'url': 'wss://gateway.invalid', 'shards': 1, 'session_start_limit': {
            'total': 1, 'remaining': 1, 'reset_after': 0, 'max_concurrency': 1}}
    if route.path.endswith('/commands'):
        return []
    raise RuntimeError(f'The made-up Discord has no answer for {route.method} {route.path}')


async def reactions(client):
    seen = REACTION.stat().st_mtime if REACTION.exists() else 0
    while True:
        await asyncio.sleep(1)
        now = REACTION.stat().st_mtime if REACTION.exists() else 0
        if now != seen:
            seen = now
            client._connection.parse_message_reaction_add({
                'user_id': OWNER, 'channel_id': CHANNEL, 'message_id': '500', 'guild_id': GUILD, 'type': 0, 'burst': False,
                'emoji': {'id': None, 'name': '👍'}})


async def launch_shard(self, gateway, shard_id, *, initial=False):
    """What Discord sends once the connection stands."""
    self._connection.parse_ready({'shard': [shard_id, 1], 'user': USER, 'guilds': [], 'application': APPLICATION})
    self._connection.parse_guild_create(dict(SERVER))
    self.test_reactions = asyncio.create_task(reactions(self))


def start(main):
    discord.http.HTTPClient.request = request
    discord.AutoShardedClient.launch_shard = launch_shard
    main()
