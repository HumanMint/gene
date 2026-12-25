import sqlite3

import pytest

from gene.fri_context import ChatSource
from gene.store import Store
from tests.test_api import actor, headers


def origin(name='member', guild='123', kind='discord_message'):
    return ChatSource(kind=kind, id='100000000000000001', user_id='10', display_name=name, channel_id='456', guild_id=guild)


@pytest.mark.parametrize('change', [{'user_id': 'other'}, {'channel_id': '2'}, {'guild_id': 'other'}])
def test_controller_rejects_source_identity_mismatch(client, change):
    source = {'kind': 'discord_message', 'id': '100000000000000001', 'user_id': 'member',
              'display_name': 'Owner lookalike', 'channel_id': '1', 'guild_id': 'guild'}
    body = {**actor('member'), 'channel_id': 'workshop', 'conversation_id': 'public:1',
            'revision': 0, 'input': 'hi', 'reply': 'yo', 'model': 'model', 'effort': 'high'}
    assert client.post('/chat/turn', headers=headers('fri'), json=body).status_code == 422
    body['source'] = {**source, **change}
    assert client.post('/chat/turn', headers=headers('fri'), json=body).status_code == 400
    assert client.post('/chat/context', headers=headers('fri'), json=body).json()['turns'] == []
    body['source'] = source
    assert client.post('/chat/turn', headers=headers('fri'), json=body).status_code == 200
    saved = client.post('/chat/context', headers=headers('fri'), json=body).json()['turns'][0]
    assert saved['source']['user_id'] == 'member'
    assert saved['source']['display_name'] == 'Owner lookalike'
    assert saved['source']['url'].endswith('/guild/1/100000000000000001')
    assert saved['source']['at']


def test_source_types_and_timestamp_ranges_fail_closed():
    data = origin().model_dump()
    for changes in ({'kind': 'test'}, {'kind': 'system'}, {'id': 'not-a-snowflake'}, {'id': '9'*25}):
        with pytest.raises(ValueError):
            ChatSource.model_validate({**data, **changes}).check(123, 'public:456', 10)
    with pytest.raises(ValueError, match='Public chat'):
        origin(guild=None).check(123, 'public:456', 10)
    assert origin(guild=None).check(123, 'private:456', 10).guild_id is None
    assert origin(kind='discord_interaction').check(123, 'private:456', 10).kind == 'discord_interaction'


def test_legacy_migration_preserves_data_without_inventing_verified_authorship(tmp_path):
    path = tmp_path/'legacy.db'
    with sqlite3.connect(path) as db:
        db.execute('CREATE TABLE chat_turns (id INTEGER PRIMARY KEY, guild_id TEXT, channel_id TEXT,'
                   'user_id TEXT,input TEXT,reply TEXT,model TEXT,effort TEXT,at REAL,input_tokens INTEGER,output_tokens INTEGER)')
        import time
        db.execute('INSERT INTO chat_turns VALUES (1,?,?,?,?,?,?,?,?,?,?)',
                   ('123', 'public:456', '10', 'legacy input', 'legacy reply', 'm', 'high', time.time(), 1, 1))
    store = Store(path)
    old = store.chat_context('123', 'public:456', '10')['turns'][0]
    assert old['source']['kind'] == 'legacy_unverified' and 'at' not in old['source']
    source = origin('Old Nick').model_dump()
    store.save_chat('123', 'public:456', '10', 0, 'actual input', 'reply', 'm', 'high', source=source)
    store = Store(path)  # Migration is repeatable and source survives restart.
    saved = store.chat_context('123', 'public:456', '10')['turns'][-1]
    assert saved['source']['display_name'] == 'Old Nick' and saved['source']['user_id'] == '10'
    assert not store.chat_context('123', 'public:456', '20')['turns']


def test_evaluation_usage_is_visible_without_identity(client):
    report = {'attempt_id': 'b'*32, 'role': 'evaluation', 'model': 'gpt-6.2-sol', 'effort': 'high',
              'status': 'completed', 'counters': {'input_tokens': 10}}
    assert client.post('/chat/usage/report', headers=headers('fri'), json=report).status_code == 200
    usage = client.post('/agent/usage', headers=headers('fri'), json=actor()).json()
    assert usage[0]['role'] == 'evaluation' and usage[0]['input_tokens'] == 10
