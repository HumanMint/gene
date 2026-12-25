
import pytest

from gene.store import Conflict, Store
from tests.test_api import actor, headers


def test_context_is_separated_and_clear_prevents_inflight_resurrection(tmp_path):
    store = Store(tmp_path / 'chat.sqlite3')
    assert store.status()['chat_model'] == 'gpt-6.2-sol'
    assert store.status()['effort'] == 'high'
    store.save_chat('guild', 'private:1', 'person', 0, 'secret', 'reply', 'model', 'high')
    assert store.chat_context('guild', 'private:1', 'person')['turns']
    for channel, user in [('public:1', 'person'), ('private:2', 'person'), ('private:1', 'other')]:
        assert not store.chat_context('guild', channel, user)['turns']
    store.add_chat_usage('a' * 32, 'model', 'high', 'completed', {'input_tokens': 100})
    store.clear_chats('person')
    with pytest.raises(Conflict, match='cleared'):
        store.save_chat('guild', 'private:1', 'person', 0, 'secret', 'late', 'model', 'high')
    assert not store.chat_context('guild', 'private:1', 'person')['turns']
    store.add_chat_usage('a' * 32, 'model', 'high', 'completed', {'input_tokens': 100})
    assert store.chat_usage()[0]['attempts'] == 1
    assert store.chat_usage()[0]['unknown_attempts'] == 1


def test_gene_and_worker_credentials_cannot_access_fri_or_approve(client):
    for role in ('runtime', 'worker', 'deploy'):
        for route in ('/chat/context', '/chat/clear', '/chat/models', '/chat/usage', '/pause', '/requests'):
            assert client.post(route, headers=headers(role), json={}).status_code == 401
    scope = {**actor('member'), 'channel_id': 'workshop', 'conversation_id': 'private:1'}
    assert client.post('/chat/context', headers=headers('fri'), json=scope).status_code == 200
    scope['channel_id'] = 'elsewhere'
    assert client.post('/chat/context', headers=headers('fri'), json=scope).status_code == 403
    for route in ('/chat/models', '/chat/usage'):
        assert client.post(route, headers=headers('fri'), json=actor('member')).status_code == 403


def test_rollback_confirmation_cannot_approve_a_different_previous_release(store):
    with store.connection() as db:
        db.execute('UPDATE settings SET value=? WHERE key="previous_sha"', ('b' * 40,))
    with pytest.raises(Conflict, match='previous release changed'):
        store.rollback('guild', 'owner', 'c' * 40)
    assert not any(job['kind'] == 'rollback' for job in store.recent())


def test_retention_expires_without_another_chat_and_keeps_only_six_turns(store):
    for index in range(9):
        store.save_chat('guild', 'private:1', 'person', 0, str(index), 'reply', 'model', 'high')
    assert len(store.chat_context('guild', 'private:1', 'person')['turns']) == 6
    with store.connection() as db:
        db.execute('UPDATE chat_turns SET at=0')
    store.status()
    with store.connection() as db:
        assert db.execute('SELECT count(*) FROM chat_turns').fetchone()[0] == 0
