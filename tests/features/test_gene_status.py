import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from redbot.core import commands

from cogs.gene.gene import Gene

NOW = 1_700_000_000
MINUTE, HOUR, DAY = 60, 3600, 86400


def environment(monkeypatch, running):
    """A cog that started `running` seconds ago, without its health task or HTTP session."""
    monkeypatch.setattr('cogs.gene.gene.time', SimpleNamespace(time=lambda: NOW))
    cog = object.__new__(Gene)
    cog.started = NOW - running
    cog.api = AsyncMock(return_value={'active_sha': 'a' * 40})
    return cog, SimpleNamespace(send=AsyncMock())


@pytest.mark.parametrize('running, words', [
    (2 * DAY + 3 * HOUR + 4 * MINUTE + 5, '2 days, 3 hours'),
    (HOUR + MINUTE, '1 hour, 1 minute'),
    (5 * MINUTE + 14.9, '5 minutes, 14 seconds'),
    (0.4, '1 second'),
    (-30, '1 second'),  # The clock was set back after the start.
])
def test_status_says_the_release_and_how_long_gene_has_been_running(monkeypatch, running, words):
    cog, ctx = environment(monkeypatch, running)
    asyncio.run(Gene.status.callback(cog, ctx))
    cog.api.assert_awaited_once_with('GET', '/status')
    ctx.send.assert_awaited_once()
    assert ctx.send.call_args.args == (
        f"Gene release: `{'a' * 40}`. Music and server tools are ready. Running for {words}.",)
    assert ctx.send.call_args.kwargs['allowed_mentions'].to_dict() == {'parse': []}


def test_status_sends_nothing_when_the_controller_is_unavailable(monkeypatch):
    cog, ctx = environment(monkeypatch, HOUR)
    cog.api.side_effect = commands.UserFeedbackCheckFailure('Controller unavailable')
    with pytest.raises(commands.UserFeedbackCheckFailure, match='Controller unavailable'):
        asyncio.run(Gene.status.callback(cog, ctx))
    ctx.send.assert_not_awaited()
