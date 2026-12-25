import datetime as dt
import itertools
import time

import discord
import pytest

from gene.store import Conflict, Store
from tests.test_api import headers
from tests.test_fri_continuity import arm, origin

# Distinct synthetic events made in the same millisecond get distinct IDs, as Discord's own sequence bits do: two
# sources sharing an ID are one message to Gene (its owner check refuses another member's press with it, #232).
SEQUENCE = itertools.count(1)


def source(age=0, user='20', channel='456', guild='123'):
    return {'kind': 'discord_message', 'id': str(discord.utils.time_snowflake(
        dt.datetime.now(dt.timezone.utc)-dt.timedelta(seconds=age))+next(SEQUENCE) % (1 << 22)), 'user_id': user,
        'channel_id': channel, 'guild_id': guild, 'display_name': 'friend'}


def test_nontext_retention_restart_erasure_and_pending_race(store):
    current = source()
    store.save_chat('123', 'public:456', '20', 0, 'gotcha', '', 'model', 'high',
                    source=current, response_kind='react', reaction='👍')
    restarted = Store(store.path)
    turn = restarted.chat_context('123', 'public:456', '20')['turns'][-1]
    assert turn['reply'] == '' and turn['reaction'] == '👍' and turn['response_kind'] == 'react'
    assert not restarted.chat_context('123', 'public:456', '21')['turns']
    restarted.personal_control('20', 'disable')
    with pytest.raises(Conflict):
        restarted.save_chat('123', 'public:456', '20', 0, 'gotcha', '', 'model', 'high',
                            source=current, response_kind='quiet')
    assert not restarted.chat_context('123', 'public:456', '20')['turns']
    restarted.personal_control('20', 'enable')
    revision = restarted.chat_context('123', 'public:1', '20')['revision']
    # A request made once memory is on again: origin() dates its message a minute back, before the erasure, and one
    # from then leaves no question pending now (HumanMint/fri#337).
    time.sleep(0.01)  # Snowflakes count milliseconds.
    asked = origin(revision=revision)
    asked['source'] = {**asked['source'], 'id': str(discord.utils.time_snowflake(dt.datetime.now(dt.timezone.utc)))}
    arm(restarted, asked)
    with pytest.raises(Conflict, match='outstanding'):
        restarted.save_chat('123', 'public:1', '20', revision, 'gotcha', '', 'model', 'high',
                            source=source(channel='1'), response_kind='quiet')
    assert restarted.chat_context('123', 'public:1', '20')['pending']


def test_controller_roundtrip_requires_fri_and_valid_nontext_shape(client):
    scope = {'guild_id': 'guild', 'channel_id': 'workshop', 'conversation_id': 'public:456', 'user_id': '20'}
    body = {**scope, 'revision': 0, 'input': 'gotcha', 'reply': '', 'response_kind': 'react',
            'reaction': '👍', 'source': source(guild='guild'), 'model': 'model', 'effort': 'high'}
    for role in ('runtime', 'worker', 'deploy'):
        assert client.post('/chat/turn', headers=headers(role), json=body).status_code == 401
    assert client.post('/chat/turn', headers=headers('fri'), json=body).status_code == 200
    turn = client.post('/chat/context', headers=headers('fri'), json=scope).json()['turns'][-1]
    assert turn['response_kind'] == 'react' and not turn['reply'] and turn['reaction'] == '👍'
    for invalid in ({'reply': 'done'}, {'reaction': '<:custom:123>'}, {'response_kind': 'reply'},
                    {'allow_closing': True}, {'notes': [{'category': 'music', 'evidence': 'I love trance'}]}):
        assert client.post('/chat/turn', headers=headers('fri'), json={**body, **invalid}).status_code == 400
