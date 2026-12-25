
import pytest

from gene.web_policy import public_query
from tests.test_api import actor, headers


@pytest.mark.parametrize('query', ['member@private.com', 'owner 123456789012345678',
    'http://127.0.0.1/config', 'https://10.0.0.1', 'http://metadata.google.internal',
    'https://user:pass@example.com', 'token=private', 'ghp_abcdefghijklmno', 'localhost secrets'])
def test_web_queries_reject_private_identifiers_and_local_addresses(query):
    assert not public_query(query, 'fri look up '+query)


def test_web_query_cannot_export_a_fact_absent_from_current_message():
    assert not public_query('a saved private fact', 'fri tell me more')
    assert not public_query('hello\nworld', 'hello\nworld') and not public_query('a'*241, 'a'*241)
    assert public_query('Python 3.15.0 release', 'fri what changed in Python 3.15.0 release')
    assert public_query('https://www.python.org/downloads/', 'check https://www.python.org/downloads/')


@pytest.mark.parametrize('status', ['completed', 'failed', 'incomplete', 'interrupted', 'invalid_output'])
def test_web_usage_delivery_is_accepted_and_idempotent(client, status):
    report = {'attempt_id': 'a'*32, 'model': 'gpt-6.2-sol', 'effort': 'high', 'status': status,
              'role': 'web_search', 'counters': {'input_tokens': 100}}
    for _ in range(2):
        assert client.post('/chat/usage/report', headers=headers('fri'), json=report).status_code == 200
    usage = client.post('/agent/usage', headers=headers('fri'), json=actor()).json()
    assert usage[0]['role'] == 'web_search' and usage[0]['attempts'] == 1
