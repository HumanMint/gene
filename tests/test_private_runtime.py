import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import discord
import pytest
import redbot.__main__ as red_main
import redbot.core.bot as red_bot

from gene.runtime import allowed_guild, install_private_runtime


@pytest.fixture
def private_red(monkeypatch):
    """The Red class install_private_runtime() puts in place, taken out again afterwards."""
    monkeypatch.setenv('GENE_GUILD_ID', '123')
    monkeypatch.setattr(red_main, 'Red', red_main.Red)
    monkeypatch.setattr(red_bot, 'RedTree', red_bot.RedTree)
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
    with patch.object(red_bot.Red, '__init__', return_value=None) as init:
        instance = private_red()
        assert init.call_args.kwargs['status'] == shown
    with patch.object(red_bot.Red, 'change_presence', new_callable=AsyncMock) as change:
        asyncio.run(instance.change_presence(status=asked))
        assert change.call_args.kwargs['status'] == shown


def test_other_server_and_dm_events_never_reach_cogs(private_red):
    with patch.object(red_bot.Red, '__init__', return_value=None):
        instance = private_red()
    with patch.object(red_bot.Red, 'dispatch') as dispatch:
        instance.dispatch('message', SimpleNamespace(guild=SimpleNamespace(id=456)))
        instance.dispatch('message', SimpleNamespace(guild=None))
        instance.dispatch('raw_reaction_add', SimpleNamespace(guild_id=456))
        instance.dispatch('interaction', SimpleNamespace(guild_id=None, message=SimpleNamespace(guild=None)))
        assert not dispatch.called
        instance.dispatch('message', SimpleNamespace(guild=SimpleNamespace(id=123)))
        dispatch.assert_called_once()


def test_red_cog_loader_does_not_confuse_gene_cog_with_control_package():
    import os
    import subprocess
    import sys
    from pathlib import Path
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
