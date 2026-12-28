import asyncio
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import discord
import pytest
import redbot.__main__ as red_main
import redbot.core.bot as red_bot
from redbot.core.bot import Red

from gene.runtime import allowed_guild, install_private_runtime


@pytest.fixture
def private_red(monkeypatch):
    """The Red class install_private_runtime() puts in place, taken out again afterwards."""
    monkeypatch.setenv('GENE_GUILD_ID', '123')
    monkeypatch.setattr(red_main, 'Red', red_main.Red)
    monkeypatch.setattr(red_bot, 'Red', red_bot.Red)
    monkeypatch.setattr(red_bot, 'RedTree', red_bot.RedTree)
    monkeypatch.setattr(Red, 'login', Red.login)
    return install_private_runtime().Red


def test_only_configured_lab_is_allowed(monkeypatch):
    monkeypatch.setenv('GENE_GUILD_ID', '123')
    assert allowed_guild(123)
    assert not allowed_guild(456)
    assert not allowed_guild(None)
    monkeypatch.delenv('GENE_GUILD_ID')
    assert not allowed_guild(123)


@pytest.mark.parametrize('setting, shown, asked', [
    (None, discord.Status.invisible, discord.Status.online),
    ('online', discord.Status.online, discord.Status.invisible)])
def test_presence_is_controlled_by_deployment_not_discord(private_red, monkeypatch, setting, shown, asked):
    monkeypatch.delenv('GENE_PRESENCE', raising=False)
    if setting:
        monkeypatch.setenv('GENE_PRESENCE', setting)
    with patch.object(Red, '__init__', return_value=None) as init:
        instance = private_red()
        assert init.call_args.kwargs['status'] == shown
    with patch.object(Red, 'change_presence', new_callable=AsyncMock) as change:
        asyncio.run(instance.change_presence(status=asked))
        assert change.call_args.kwargs['status'] == shown


def test_other_server_and_dm_events_never_reach_cogs(private_red):
    with patch.object(Red, '__init__', return_value=None):
        instance = private_red()
    with patch.object(Red, 'dispatch') as dispatch:
        instance.dispatch('message', SimpleNamespace(guild=SimpleNamespace(id=456)))
        instance.dispatch('message', SimpleNamespace(guild=None))
        instance.dispatch('raw_reaction_add', SimpleNamespace(guild_id=456))
        instance.dispatch('interaction', SimpleNamespace(guild_id=None, message=SimpleNamespace(guild=None)))
        assert not dispatch.called
        instance.dispatch('message', SimpleNamespace(guild=SimpleNamespace(id=123)))
        dispatch.assert_called_once()


def start_up(tmp_path, code, **settings):
    """Runs the code in its own process, next to a new Red instance named as gene.runtime.main() expects."""
    root = Path(__file__).resolve().parents[1]
    env = {key: value for key, value in os.environ.items() if not key.startswith(('GENE_', 'RED_', 'DISCORD_'))}
    # On macOS, Red ignores XDG_CONFIG_HOME and keeps its instance list under HOME.
    env.update(PYTHONPATH=str(root / 'src'), HOME=str(tmp_path), XDG_CONFIG_HOME=str(tmp_path / 'config'),
               GENE_GUILD_ID='123', GENE_OWNER_ID='1' * 18, GENE_COG_PATH=str(root / 'cogs'),
               DISCORD_TOKEN='placeholder', **settings)
    for command in (
            [Path(sys.executable).with_name('redbot-setup'), '--no-prompt', '--instance-name', 'gene',
             '--data-path', tmp_path / 'data', '--backend', 'json'],
            [sys.executable, '-c', code]):
        result = subprocess.run(command, cwd=root, env=env, capture_output=True, text=True, timeout=120)
        assert result.returncode == 0, result.stderr
    return result.stdout.splitlines()


@pytest.mark.parametrize('settings, shown', [({}, 'invisible'), ({'GENE_PRESENCE': 'online'}, 'online')])
def test_red_start_up_builds_the_private_bot(tmp_path, settings, shown):
    code = '''
import sys
from types import SimpleNamespace as Item
from unittest.mock import AsyncMock, patch
import discord
import redbot.__main__ as red_main
from redbot.core.bot import Red
import gene.runtime

requests = []

async def request(self, route, **kwargs):
    requests.append(route.path)
    raise ConnectionError('no network in tests')

async def refused(bot):
    try:
        await bot.login('placeholder')
    except (ConnectionError, RuntimeError) as error:
        return str(error)

async def run_bot(red, cli_flags):
    assert type(red).__module__ == 'gene.runtime' and type(red).__name__ == 'PrivateRed', type(red)
    assert type(red.tree).__module__ == 'gene.runtime' and type(red.tree).__name__ == 'PrivateTree', type(red.tree)
    ours, other, direct = (Item(guild=guild) for guild in (Item(id=123), Item(id=456), None))
    with patch.object(Red, 'dispatch') as dispatch, \\
            patch.object(Red, 'process_commands', new_callable=AsyncMock) as process_commands:
        for message in (other, direct, ours):
            red.dispatch('message', message)
            await red.process_commands(message)
    dispatch.assert_called_once_with('message', ours)
    process_commands.assert_awaited_once_with(ours)
    assert await red.tree.interaction_check(Item(guild_id=456)) is False
    intents = discord.Intents.all()
    intents.members = intents.presences = False
    assert red.intents == intents, dict(red.intents)

    discord.http.HTTPClient.request = request
    plain = Red(cli_flags=cli_flags, intents=intents)
    assert await refused(plain) == "Red did not build Gene's bot class; refusing to log in"
    assert requests == []
    assert await refused(red) == 'no network in tests'
    assert requests == ['/users/@me']
    print('checked', red.status)
    sys.exit(0)

red_main.run_bot = run_bot
gene.runtime.main()
'''
    assert f'checked {shown}' in start_up(tmp_path, code, **settings)


def test_red_early_exit_commands_build_the_private_bot(tmp_path):
    code = '''
import sys
from gene.runtime import install_private_runtime
red_main = install_private_runtime()

async def debug_info(red, cli_flags):
    print('built', type(red).__module__, type(red).__name__, type(red.tree).__name__)

red_main.debug_info = debug_info
sys.argv = ['redbot', 'gene', '--debuginfo']
red_main.main()
'''
    assert 'built gene.runtime PrivateRed PrivateTree' in start_up(tmp_path, code)


def test_red_cog_loader_does_not_confuse_gene_cog_with_control_package():
    root = Path(__file__).resolve().parents[1]
    code = '''
import importlib.util
import gene.runtime
spec = importlib.util.spec_from_file_location('gene', 'cogs/gene/__init__.py')
cog = spec.loader.load_module()
assert cog.Gene.__module__ == 'gene.gene'
'''
    result = subprocess.run([sys.executable, '-c', code], cwd=root,
                            env={**os.environ, 'PYTHONPATH': str(root / 'src')}, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
